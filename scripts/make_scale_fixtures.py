"""Generate recorded-style scale logs in data/fixtures/scale/ from the simulator + firmware emulator.

Each file is JSONL ``{"t": host_seconds, "line": "<firmware NDJSON>"}``, the same format
``python -m app.sensors.cli monitor --record`` writes from a real scale. These are SIMULATED
recordings (noise, drift, bump, lift, disconnect profiles); replace or add real ones as they are
captured. Run from backend/: ``uv run python ../scripts/make_scale_fixtures.py``.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

from app.sensors.emulator import FirmwareEmulator
from app.sensors.sim_scale import SimulatedScale

OUT = Path(__file__).resolve().parents[1] / "data" / "fixtures" / "scale"


def pour_500g() -> tuple[SimulatedScale, FirmwareEmulator, float]:
    s = SimulatedScale(seed=11, bowl_g=420.0, noise_g=0.4)
    s.pour(4.0, 500.0, rate=40.0)
    return s, FirmwareEmulator(s), 25.0


def drift() -> tuple[SimulatedScale, FirmwareEmulator, float]:
    s = SimulatedScale(seed=12, bowl_g=420.0, noise_g=0.3, drift_g_per_s=0.01)
    s.pour(5.0, 150.0, rate=30.0)
    return s, FirmwareEmulator(s), 180.0


def bump() -> tuple[SimulatedScale, FirmwareEmulator, float]:
    s = SimulatedScale(seed=13, bowl_g=420.0, noise_g=0.4)
    s.pour(3.0, 200.0, rate=40.0)
    s.bump(15.0, 60.0, duration=0.4)
    return s, FirmwareEmulator(s), 25.0


def lift() -> tuple[SimulatedScale, FirmwareEmulator, float]:
    s = SimulatedScale(seed=14, bowl_g=420.0, noise_g=0.4)
    s.pour(3.0, 100.0, rate=40.0)
    s.lift(10.0, 16.0)
    return s, FirmwareEmulator(s), 25.0


def disconnect() -> tuple[SimulatedScale, FirmwareEmulator, float]:
    s = SimulatedScale(seed=15, bowl_g=420.0, noise_g=0.4)
    s.pour(3.0, 300.0, rate=30.0)
    s.disconnect(6.0, 5.0)  # USB link drops mid-pour; the pour finishes meanwhile
    return s, FirmwareEmulator(s), 20.0


def hx711_missing() -> tuple[SimulatedScale, FirmwareEmulator, float]:
    s = SimulatedScale(seed=16, bowl_g=420.0, noise_g=0.4)
    emu = FirmwareEmulator(s, hx711_missing=[(5.0, 8.0)])
    s.spike(12.0)  # one saturated sample as well
    return s, emu, 15.0


PROFILES: dict[str, Callable[[], tuple[SimulatedScale, FirmwareEmulator, float]]] = {
    "pour_500g": pour_500g,
    "drift": drift,
    "bump": bump,
    "lift": lift,
    "disconnect": disconnect,
    "hx711_missing": hx711_missing,
}


def record(name: str) -> list[dict[str, object]]:
    """Run one profile at 10 lines/s."""
    _, emu, dur = PROFILES[name]()
    rows: list[dict[str, object]] = [{"t": 0.0, "line": emu.hello()}]
    for i in range(1, int(dur * 10) + 1):
        t = round(i * 0.1, 1)
        line = emu.sample(t, int(t * 1000))
        if line is not None:
            rows.append({"t": t, "line": line})
    return rows


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for name in PROFILES:
        path = OUT / f"{name}.jsonl"
        rows = record(name)
        path.write_text("".join(json.dumps(r, separators=(",", ":")) + "\n" for r in rows))
        print(f"wrote {path.relative_to(OUT.parents[2])} ({len(rows)} lines)")


if __name__ == "__main__":
    main()
