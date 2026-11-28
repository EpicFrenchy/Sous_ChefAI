"""Scale command line: list ports, watch live raw and filtered weight, tare, calibrate.

    uv run python -m app.sensors.cli ports
    uv run python -m app.sensors.cli monitor [--port P] [--record out.jsonl] [--sim]
    uv run python -m app.sensors.cli tare [--port P]
    uv run python -m app.sensors.cli calibrate [--port P]      # guided, interactive
    uv run python -m app.sensors.cli info [--port P]

``--sim`` runs against the firmware emulator on a simulated load cell (no hardware). ``--record``
writes every line received to the fixture format replayed by ``RecordedScaleSource``.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TextIO, TypeVar

from app.events.clock import RealClock
from app.sensors.base import ScaleReading
from app.sensors.emulator import EmulatorPort, FirmwareEmulator
from app.sensors.serial_scale import SerialScale, list_serial_ports
from app.sensors.sim_scale import SimulatedScale
from app.sensors.source import CommandResult
from app.sensors.weight_tracker import TrackerParams, WeightTracker

T = TypeVar("T")


def make_scale(args: argparse.Namespace, clock: RealClock) -> SerialScale:
    """A SerialScale on the given port, or on the emulator with ``--sim``."""
    if args.sim:
        sim = SimulatedScale(seed=1, bowl_g=0.0, noise_g=0.4)
        sim.pour(3.0, 500.0, rate=50.0)  # something to look at
        port = EmulatorPort(FirmwareEmulator(sim), clock)
        return SerialScale(clock, port.device, opener=port.open, list_ports=port.ports)
    return SerialScale(clock, args.port)


def format_status(r: ScaleReading, tr: WeightTracker) -> str:
    """One status line: raw, gross, filtered net, stability, rate."""
    if r.grams is None:
        return "no data (disconnected?)"
    net = tr.net
    parts = [
        f"raw {r.raw if r.raw is not None else '-':>9}",
        f"gross {r.grams:8.1f} g",
        f"net {net:8.1f} g" if net is not None else "net        -",
        "STABLE" if tr.stable else "moving",
        f"{tr.pour.rate:+6.1f} g/s",
    ]
    if r.fault:
        parts.append(r.fault.upper())
    if r.saturated:
        parts.append("SATURATED")
    return "  ".join(parts)


async def run_monitor(
    scale: SerialScale,
    seconds: float | None,
    record: TextIO | None,
    out: Callable[[str], None],
) -> None:
    """Print live readings until interrupted (or for ``seconds``)."""
    tr = WeightTracker(TrackerParams.for_hx711())
    loop = asyncio.get_running_loop()
    start = loop.time()
    t0 = scale.clock.monotonic()
    tared = False
    if record is not None:
        rec = record

        def write(t: float, line: str) -> None:
            rec.write(json.dumps({"t": round(t - t0, 3), "line": line}) + "\n")

        scale.on_line = write
    async for r in scale.readings():
        for ev in tr.update(r):
            out(f"  event: {type(ev).__name__}")
        if not tared and r.grams is not None and tr.filt.full:
            tr.tare()
            tared = True
        out(format_status(r, tr))
        if seconds is not None and loop.time() - start >= seconds:
            break
    await scale.close()


async def with_stream(scale: SerialScale, fn: Callable[[], Awaitable[T]]) -> T:
    """Run ``fn`` while readings stream in the background (replies are read by the stream)."""

    async def pump() -> None:
        async for _ in scale.readings():
            pass

    task = asyncio.create_task(pump())
    try:
        for _ in range(100):
            if scale.connected:
                break
            await asyncio.sleep(0.1)
        if not scale.connected:
            raise SystemExit("no scale found (check the USB cable, or pass --port)")
        await asyncio.sleep(1.2)  # fill the firmware's stability window
        return await fn()
    finally:
        await scale.close()
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def calibrate(
    scale: SerialScale, ask: Callable[[str], str], out: Callable[[str], None]
) -> None:
    """Guided calibration (docs/hardware.md)."""

    async def steps() -> None:
        out("Calibration. Let the scale warm up for 10-15 minutes first.")
        ask("1) Remove everything from the platform, then press Enter. ")
        await _retry(scale.tare, out, "TARE")
        grams = float(ask("2) Put a known weight in the middle. Its weight in grams: "))
        await _retry(lambda: scale.calibrate(grams), out, "CAL")
        second = ask("3) Optional: a second, heavier weight in grams (Enter to skip): ").strip()
        if second:
            g2 = float(second)
            ask(f"   Put the {g2:g} g weight on, then press Enter. ")
            await _retry(lambda: scale.calibrate(g2), out, "CAL")
        res = await scale.get_cal()
        out(f"Stored calibration: {res.data}")

    await with_stream(scale, steps)


async def _retry(
    cmd: Callable[[], Awaitable[CommandResult]], out: Callable[[str], None], name: str
) -> None:
    for _ in range(5):
        r = await cmd()
        if r.ok:
            out(f"   {name} ok {r.data}")
            return
        out(f"   {name} failed: {r.err}")
        if r.err != "NOT_STABLE":
            raise SystemExit(1)
        await asyncio.sleep(1.0)
    raise SystemExit(f"{name}: reading never settled")


def main(argv: list[str] | None = None) -> None:
    """Entry point."""
    ap = argparse.ArgumentParser(
        prog="python -m app.sensors.cli", description=__doc__.split("\n")[0]
    )
    ap.add_argument("command", choices=["ports", "monitor", "tare", "calibrate", "info"])
    ap.add_argument("--port", help="serial port (default: auto-detect)")
    ap.add_argument("--sim", action="store_true", help="use the firmware emulator, no hardware")
    ap.add_argument("--seconds", type=float, help="monitor: stop after this long")
    ap.add_argument("--record", type=Path, help="monitor: write readings to this JSONL file")
    args = ap.parse_args(argv)

    if args.command == "ports":
        for p in list_serial_ports():
            ids = f"{p.vid:04X}:{p.pid:04X}" if p.vid is not None and p.pid is not None else "-"
            print(f"{p.device}\t{ids}\t{p.description}")
        return
    clock = RealClock()
    scale = make_scale(args, clock)

    async def go() -> None:
        if args.command == "monitor":
            rec = args.record.open("w") if args.record else None
            try:
                await run_monitor(scale, args.seconds, rec, lambda s: print(s, flush=True))
            finally:
                if rec:
                    rec.close()
        elif args.command == "tare":
            r = await with_stream(scale, scale.tare)
            print(r)
        elif args.command == "info":
            r = await with_stream(scale, scale.get_cal)
            print(scale.info(), r)
        elif args.command == "calibrate":
            await calibrate(scale, input, print)

    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(go())


if __name__ == "__main__":
    main(sys.argv[1:])
