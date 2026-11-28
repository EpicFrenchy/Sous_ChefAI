"""``SerialScale``: the ESP32 + HX711 firmware over USB serial (``docs/scale_protocol.md``).

- **Auto-detect**: with no port given, candidate ports are tried in order (known USB-serial
  bridge VID:PIDs first: CP210x, CH340, CH9102, FTDI, ESP32-S2/S3 native USB). A port is accepted
  when it answers ``PING`` or sends the boot banner within ``handshake_s``. Opening the port
  resets most ESP32 dev boards, so ``PING`` is re-sent halfway through the handshake.
- **Heartbeats**: while no line arrives the stream yields ``grams=None`` every ``heartbeat_s``,
  so the tracker declares ``ScaleDisconnected`` after its own timeout.
- **Reconnect**: after a read error, EOF or ``dead_after_s`` of silence the port is closed and
  re-opened with exponential backoff. ``on_status`` hears every change.
- **Commands** (``tare``, ``calibrate``, ``get_cal``, ``reset_cal``, ``ping``) are matched to
  replies by name; replies are only read while ``readings()`` is being iterated.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from app.events.clock import Clock
from app.sensors.base import ScaleReading
from app.sensors.protocol import (
    BAUD,
    Ack,
    DeviceError,
    Garbage,
    Hello,
    Reading,
    cal_command,
    parse_line,
)
from app.sensors.source import CommandResult, SourceStatus, ack_result, reading_from_message

log = logging.getLogger(__name__)

#: (vid, pid) of USB-serial bridges found on ESP32 dev boards.
KNOWN_USB_IDS: frozenset[tuple[int, int]] = frozenset(
    {
        (0x10C4, 0xEA60),  # Silicon Labs CP210x
        (0x1A86, 0x7523),  # WCH CH340
        (0x1A86, 0x55D4),  # WCH CH9102
        (0x0403, 0x6001),  # FTDI FT232R
        (0x0403, 0x6015),  # FTDI FT231X
        (0x303A, 0x1001),  # Espressif native USB (S2/S3/C3)
    }
)
PORT_NAME_HINTS = ("ttyUSB", "ttyACM", "usbserial", "usbmodem", "wchusbserial", "COM")


class LineReader(Protocol):
    """The read half of a serial link."""

    async def readline(self) -> bytes:
        """One line including the newline; ``b""`` at EOF."""


class LineWriter(Protocol):
    """The write half of a serial link."""

    def write(self, data: bytes) -> None:
        """Queue bytes."""

    async def drain(self) -> None:
        """Flush."""

    def close(self) -> None:
        """Close the port."""


Opener = Callable[[str], Awaitable[tuple[LineReader, LineWriter]]]


@dataclass(frozen=True)
class PortInfo:
    """A serial port as listed by the OS."""

    device: str
    vid: int | None = None
    pid: int | None = None
    description: str = ""


async def open_serial(port: str) -> tuple[LineReader, LineWriter]:
    """Open a real serial port at the protocol's baud rate."""
    import serial_asyncio  # type: ignore[import-untyped]

    reader, writer = await serial_asyncio.open_serial_connection(url=port, baudrate=BAUD)
    return reader, writer


def list_serial_ports() -> list[PortInfo]:
    """Serial ports on this machine."""
    from serial.tools import list_ports  # type: ignore[import-untyped]

    return [PortInfo(p.device, p.vid, p.pid, p.description or "") for p in list_ports.comports()]


def candidate_ports(ports: Sequence[PortInfo]) -> list[str]:
    """Ports worth probing, best first: known bridges, then plausible names."""
    known = [p.device for p in ports if (p.vid, p.pid) in KNOWN_USB_IDS]
    named = [
        p.device
        for p in ports
        if p.device not in known and any(h in p.device for h in PORT_NAME_HINTS)
    ]
    return known + named


class SerialScale:
    """Scale source over USB serial."""

    def __init__(
        self,
        clock: Clock,
        port: str | None = None,
        *,
        opener: Opener = open_serial,
        list_ports: Callable[[], list[PortInfo]] = list_serial_ports,
        heartbeat_s: float = 0.25,
        dead_after_s: float = 3.0,
        handshake_s: float = 3.0,
        backoff_s: Sequence[float] = (0.5, 1.0, 2.0, 4.0, 5.0),
        command_timeout_s: float = 2.0,
        on_status: Callable[[SourceStatus], None] | None = None,
        on_line: Callable[[float, str], None] | None = None,
    ) -> None:
        self.clock = clock
        self.port = port
        self.opener = opener
        self.list_ports = list_ports
        self.heartbeat_s = heartbeat_s
        self.dead_after_s = dead_after_s
        self.handshake_s = handshake_s
        self.backoff_s = tuple(backoff_s)
        self.command_timeout_s = command_timeout_s
        self.on_status = on_status
        #: Hears every received line (host time, text): used to record fixtures.
        self.on_line = on_line
        self.connected_port: str | None = None
        self.hello: Hello | None = None
        self.device_errors: list[str] = []
        self.garbage_lines = 0
        self.reconnects = 0
        self._reader: LineReader | None = None
        self._writer: LineWriter | None = None
        self._pending: dict[str, asyncio.Future[Ack]] = {}
        self._closed = False

    # --- status -------------------------------------------------------------------------
    @property
    def connected(self) -> bool:
        """Whether a port is open and answered the handshake."""
        return self._writer is not None

    def _status(self, connected: bool, detail: str) -> None:
        st = SourceStatus(self.clock.monotonic(), connected, detail)
        log.info("scale %s: %s", "connected" if connected else "disconnected", detail)
        if self.on_status:
            self.on_status(st)

    # --- connection -----------------------------------------------------------------------
    async def _read_with_timeout(self, reader: LineReader, timeout: float) -> bytes | None:
        try:
            return await asyncio.wait_for(reader.readline(), timeout)
        except TimeoutError:
            return None

    async def _handshake(self, reader: LineReader, writer: LineWriter) -> bool:
        writer.write(b"PING\n")
        await writer.drain()
        loop = asyncio.get_running_loop()
        start = loop.time()
        resent = False
        while (left := self.handshake_s - (loop.time() - start)) > 0:
            if not resent and loop.time() - start > self.handshake_s / 2:
                writer.write(b"PING\n")
                await writer.drain()
                resent = True
            line = await self._read_with_timeout(reader, min(left, self.handshake_s / 4))
            if line is None:
                continue
            if line == b"":
                return False
            msg = parse_line(line)
            if isinstance(msg, Hello):
                self.hello = msg
                return True
            if isinstance(msg, Ack) and msg.command == "PING" and msg.ok:
                return True
            if isinstance(msg, Garbage):
                self.garbage_lines += 1
        return False

    async def _connect_once(self) -> bool:
        ports = [self.port] if self.port else candidate_ports(self.list_ports())
        for port in ports:
            try:
                reader, writer = await self.opener(port)
            except (OSError, ValueError) as e:
                log.debug("cannot open %s: %s", port, e)
                continue
            try:
                ok = await self._handshake(reader, writer)
            except (OSError, ValueError):
                ok = False
            if ok:
                self._reader, self._writer = reader, writer
                self.connected_port = port
                self._status(True, port)
                return True
            with contextlib.suppress(Exception):
                writer.close()
        return False

    def _drop(self, why: str) -> None:
        if self._writer is not None:
            with contextlib.suppress(Exception):
                self._writer.close()
        self._reader = self._writer = None
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(ConnectionError(why))
        self._pending.clear()
        self._status(False, why)

    # --- stream -------------------------------------------------------------------------
    async def readings(self) -> AsyncIterator[ScaleReading]:
        """Readings forever, reconnecting as needed, until ``close()``."""
        attempt = 0
        while not self._closed:
            if self._reader is None:
                if await self._connect_once():
                    if attempt:
                        self.reconnects += 1
                    attempt = 0
                else:
                    wait = self.backoff_s[min(attempt, len(self.backoff_s) - 1)]
                    attempt += 1
                    end = self.clock.monotonic() + wait
                    while not self._closed and self.clock.monotonic() < end:
                        yield ScaleReading(self.clock.monotonic(), None)
                        await self.clock.sleep(min(self.heartbeat_s, wait))
                    continue
            assert self._reader is not None
            silent = 0.0
            while self._reader is not None and not self._closed:
                try:
                    line = await self._read_with_timeout(self._reader, self.heartbeat_s)
                except Exception as e:  # serial errors are not all OSError subclasses
                    self._drop(f"read error: {e}")
                    break
                now = self.clock.monotonic()
                if line is None:
                    silent += self.heartbeat_s
                    yield ScaleReading(now, None)
                    if silent >= self.dead_after_s:
                        self._drop("no data")
                    continue
                if line == b"":
                    self._drop("port closed")
                    break
                silent = 0.0
                if self.on_line:
                    self.on_line(now, line.decode("utf-8", errors="replace").strip())
                r = self._handle(parse_line(line), now)
                if r is not None:
                    yield r
        if self._writer is not None:
            self._drop("closed")

    def _handle(self, msg: object, now: float) -> ScaleReading | None:
        if isinstance(msg, Reading):
            return reading_from_message(msg, now)
        if isinstance(msg, Ack):
            fut = self._pending.pop(msg.command, None)
            if fut is not None and not fut.done():
                fut.set_result(msg)
        elif isinstance(msg, Hello):
            self.hello = msg  # the board rebooted (watchdog or reset)
        elif isinstance(msg, DeviceError):
            self.device_errors.append(msg.code)
            log.warning("scale reports %s", msg.code)
        elif isinstance(msg, Garbage):
            self.garbage_lines += 1
        return None

    # --- commands -----------------------------------------------------------------------
    async def command(self, line: str) -> CommandResult:
        """Send a command and wait for its reply (``readings()`` must be running)."""
        if self._writer is None:
            return CommandResult(False, "NOT_CONNECTED")
        name = line.split(":", 1)[0].upper()
        fut: asyncio.Future[Ack] = asyncio.get_running_loop().create_future()
        self._pending[name] = fut
        try:
            self._writer.write(line.encode() + b"\n")
            await self._writer.drain()
            ack = await asyncio.wait_for(fut, self.command_timeout_s)
        except TimeoutError:
            self._pending.pop(name, None)
            return CommandResult(False, "TIMEOUT")
        except (ConnectionError, OSError) as e:
            return CommandResult(False, "NOT_CONNECTED", {"detail": str(e)})
        return ack_result(ack)

    async def tare(self) -> CommandResult:
        """Zero the empty platform (saved on the device)."""
        return await self.command("TARE")

    async def calibrate(self, grams: float) -> CommandResult:
        """Calibrate with ``grams`` on the platform."""
        return await self.command(cal_command(grams))

    async def get_cal(self) -> CommandResult:
        """Stored calibration."""
        return await self.command("GET_CAL")

    async def reset_cal(self) -> CommandResult:
        """Forget the calibration."""
        return await self.command("RESET_CAL")

    async def ping(self) -> CommandResult:
        """Versions."""
        return await self.command("PING")

    async def close(self) -> None:
        """Stop the stream and close the port."""
        self._closed = True
        if self._writer is not None:
            self._drop("closed")

    def info(self) -> dict[str, Any]:
        """Connection summary for the CLI and dashboard."""
        return {
            "port": self.connected_port,
            "connected": self.connected,
            "fw": self.hello.fw if self.hello else None,
            "sps": self.hello.sps if self.hello else None,
            "reconnects": self.reconnects,
            "device_errors": list(self.device_errors),
        }
