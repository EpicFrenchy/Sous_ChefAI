"""A software stand-in for the scale firmware, for tests, the CLI's ``--sim`` mode and fixtures.

``FirmwareEmulator`` turns a ``SimulatedScale`` into the same NDJSON lines the ESP32 sends
(``docs/scale_protocol.md``) and answers the same commands. It mirrors the message formats of
``firmware/lib/scale_core/scale_core.h`` but is simpler: one-point calibration only, and the
stability hint is a range test. The C++ core is the reference; the shared test vector
(``data/fixtures/scale/firmware_lines.txt``) checks the formats agree.

``EmulatorPort`` gives it a serial-port shape (``opener`` for ``SerialScale``), including the
ESP32's reset-on-open boot noise, unplugging and a missing HX711.
"""

from __future__ import annotations

import asyncio
import json
import statistics
from collections import deque
from dataclasses import dataclass, field

from app.events.clock import Clock
from app.sensors.serial_scale import LineReader, LineWriter, PortInfo
from app.sensors.sim_scale import SimulatedScale

BOOT_NOISE = (
    b"ets Jun  8 2016 00:22:57\r\n",
    b"rst:0x1 (POWERON_RESET),boot:0x13 (SPI_FAST_FLASH_BOOT)\r\n",
)


@dataclass
class FirmwareEmulator:
    """Protocol-level model of the firmware on top of a simulated load cell."""

    scale: SimulatedScale
    counts_per_g: float = 420.0
    #: Raw counts with an empty platform (the bridge's natural offset).
    zero_counts: int = 84_000
    sps: int = 10
    calibrated: bool = True
    capacity_g: float = 5000.0
    #: (start, end) times when the HX711 does not answer.
    hx711_missing: list[tuple[float, float]] = field(default_factory=list)
    offset: int = 0
    _window: deque[int] = field(default_factory=lambda: deque(maxlen=8))
    _missing_reported: bool = False
    _recovering: bool = False

    def __post_init__(self) -> None:
        if self.calibrated and self.offset == 0:
            self.offset = self.zero_counts

    def hello(self) -> str:
        """Boot banner."""
        cal = "true" if self.calibrated else "false"
        return f'{{"hello":"sous-chef-scale","fw":"0.1.0","proto":1,"sps":{self.sps},"cal":{cal}}}'

    def _raw(self, t: float) -> int | None:
        r = self.scale.sample(t)
        if r.grams is None:
            return None
        if r.saturated:
            return 0x7FFFFF
        return round(self.zero_counts + r.grams * self.counts_per_g)

    def sample(self, t: float, device_ms: int) -> str | None:
        """The line for a sample at time ``t``, or None (no line: chip missing, reported once)."""
        if any(a <= t < b for a, b in self.hx711_missing):
            self._window.clear()
            if self._missing_reported:
                return None
            self._missing_reported = True
            self._recovering = True
            return '{"err":"HX711_NOT_FOUND"}'
        raw = self._raw(t)
        if raw is None:  # simulator "disconnected": the USB link is down; nothing arrives
            return None
        self._missing_reported = False
        extra = ""
        if self._recovering:
            self._recovering = False
            extra = ',"recovered":true'
        if raw >= 0x7FFFFF:
            self._window.clear()
            return f'{{"t":{device_ms},"g":null,"raw":{raw},"stable":false,"sat":true{extra}}}'
        self._window.append(raw)
        if not self.calibrated:
            return f'{{"t":{device_ms},"g":null,"raw":{raw},"stable":false,"uncal":true{extra}}}'
        g = (raw - self.offset) / self.counts_per_g
        stable = len(self._window) == 8 and (max(self._window) - min(self._window)) <= (
            2.0 * self.counts_per_g
        )
        gs = f"{round(g, 1) + 0.0:.1f}"
        flag = ',"implausible":true' if abs(g) > self.capacity_g * 1.5 else ""
        st = "true" if stable else "false"
        return f'{{"t":{device_ms},"g":{gs},"raw":{raw},"stable":{st}{flag}{extra}}}'

    def command(self, line: str) -> str | None:
        """Reply to one command line (None for a blank line)."""
        s = line.strip().upper()
        if not s:
            return None
        stable = len(self._window) == 8 and statistics.pstdev(self._window) <= 400
        if s == "PING":
            cal = "true" if self.calibrated else "false"
            return f'{{"ack":"PING","ok":true,"fw":"0.1.0","proto":1,"sps":{self.sps},"cal":{cal}}}'
        if s == "GET_CAL":
            return json.dumps(
                {
                    "ack": "GET_CAL",
                    "ok": True,
                    "offset": self.offset,
                    "scale": round(self.counts_per_g, 4),
                    "points": 1,
                    "valid": self.calibrated,
                },
                separators=(",", ":"),
            )
        if s == "RESET_CAL":
            self.calibrated = False
            return '{"ack":"RESET_CAL","ok":true}'
        if s == "TARE":
            if not stable:
                return '{"ack":"TARE","ok":false,"err":"NOT_STABLE"}'
            self.offset = round(statistics.mean(self._window))
            return f'{{"ack":"TARE","ok":true,"offset":{self.offset}}}'
        if s.startswith("CAL:"):
            try:
                grams = float(s[4:])
            except ValueError:
                return '{"ack":"CAL","ok":false,"err":"BAD_ARGUMENT"}'
            if not 10 <= grams <= 20000:
                return '{"ack":"CAL","ok":false,"err":"CAL_OUT_OF_RANGE"}'
            if not stable:
                return '{"ack":"CAL","ok":false,"err":"NOT_STABLE"}'
            delta = statistics.mean(self._window) - self.offset
            if abs(delta) < 500:
                return '{"ack":"CAL","ok":false,"err":"NO_LOAD"}'
            self.counts_per_g = delta / grams
            self.calibrated = True
            return (
                f'{{"ack":"CAL","ok":true,"scale":{self.counts_per_g:.4f},'
                f'"offset":{self.offset},"points":1}}'
            )
        return '{"ack":"NONE","ok":false,"err":"UNKNOWN_COMMAND"}'


class EmulatorPort:
    """A fake serial port backed by a ``FirmwareEmulator``, paced by a clock."""

    def __init__(
        self,
        emulator: FirmwareEmulator,
        clock: Clock,
        device: str = "/dev/ttyUSB0",
        rate_hz: float | None = None,
    ) -> None:
        self.emu = emulator
        self.clock = clock
        self.device = device
        self.period = 1.0 / (rate_hz or emulator.sps)
        self.plugged = True
        self.opens = 0
        self.written: list[str] = []
        self._replies: asyncio.Queue[bytes] = asyncio.Queue()
        self._generation = 0
        self._boot_t = 0.0

    def ports(self) -> list[PortInfo]:
        """What the OS would list."""
        return [PortInfo(self.device, 0x10C4, 0xEA60, "CP2102 USB to UART")] if self.plugged else []

    def unplug(self) -> None:
        """Pull the USB cable: open readers see EOF and opening fails."""
        self.plugged = False
        self._generation += 1
        self._replies.put_nowait(b"")

    def plug(self) -> None:
        """Plug it back in."""
        self.plugged = True

    async def open(self, device: str) -> tuple[LineReader, LineWriter]:
        """``SerialScale`` opener."""
        if not self.plugged or device != self.device:
            raise OSError(f"could not open port {device}")
        self.opens += 1
        self._generation += 1
        self._replies = asyncio.Queue()
        for b in BOOT_NOISE:  # opening the port resets the board
            self._replies.put_nowait(b)
        self._replies.put_nowait(self.emu.hello().encode() + b"\n")
        self._boot_t = self.clock.monotonic()
        return _Reader(self, self._generation), _Writer(self, self._generation)


class _Reader:
    def __init__(self, port: EmulatorPort, gen: int) -> None:
        self.port, self.gen = port, gen

    async def readline(self) -> bytes:
        p = self.port
        while True:
            if self.gen != p._generation or not p.plugged:
                return b""
            if not p._replies.empty():
                return p._replies.get_nowait()
            await p.clock.sleep(p.period)
            if self.gen != p._generation or not p.plugged:
                return b""
            if not p._replies.empty():
                return p._replies.get_nowait()
            now = p.clock.monotonic()
            line = p.emu.sample(now, int((now - p._boot_t) * 1000))
            if line is not None:
                return line.encode() + b"\n"


class _Writer:
    def __init__(self, port: EmulatorPort, gen: int) -> None:
        self.port, self.gen = port, gen
        self._buf = b""

    def write(self, data: bytes) -> None:
        p = self.port
        if self.gen != p._generation or not p.plugged:
            raise OSError("port closed")
        self._buf += data
        while b"\n" in self._buf:
            line, self._buf = self._buf.split(b"\n", 1)
            text = line.decode()
            p.written.append(text)
            reply = p.emu.command(text)
            if reply is not None:
                p._replies.put_nowait(reply.encode() + b"\n")

    async def drain(self) -> None:
        return None

    def close(self) -> None:
        return None
