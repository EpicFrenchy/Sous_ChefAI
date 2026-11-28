"""H2: scale protocol, signal processing, recorded fixtures, SerialScale against the emulator."""

from __future__ import annotations

import asyncio
import io
from contextlib import redirect_stdout
from dataclasses import replace
from pathlib import Path

import pytest

from app.domain.events import (
    BowlLifted,
    BowlReplaced,
    EventBase,
    Overshoot,
    PourProgress,
    ScaleDisconnected,
    ScaleReconnected,
    TargetReached,
)
from app.events.clock import RealClock
from app.scenarios.dsl import load_scenario
from app.scenarios.runner import run_scenario
from app.sensors.base import ScaleReading
from app.sensors.emulator import EmulatorPort, FirmwareEmulator
from app.sensors.pour import slope
from app.sensors.processing import BumpDetector, DriftCompensator, DriftParams, MedianEma, Stability
from app.sensors.protocol import (
    Ack,
    DeviceError,
    Garbage,
    Hello,
    Reading,
    cal_command,
    parse_line,
)
from app.sensors.serial_scale import PortInfo, SerialScale, candidate_ports
from app.sensors.sim_scale import SimulatedScale
from app.sensors.source import (
    BleScale,
    RecordedScaleSource,
    SimulatedScaleSource,
    SourceStatus,
    feed_tracker,
)
from app.sensors.weight_tracker import TrackerParams, WeightTracker

ROOT = Path(__file__).resolve().parents[3]
FIX = ROOT / "data" / "fixtures" / "scale"


# --- protocol -------------------------------------------------------------------------------
def test_shared_vector_from_the_cpp_core_parses() -> None:
    lines = (FIX / "firmware_lines.txt").read_text().splitlines()
    msgs = [parse_line(x) for x in lines]
    assert not [m for m in msgs if isinstance(m, Garbage)]
    assert isinstance(msgs[0], Hello) and msgs[0].proto == 1 and not msgs[0].calibrated
    readings = [m for m in msgs if isinstance(m, Reading)]
    assert readings[0].uncalibrated and readings[0].grams is None
    assert any(r.grams == 500.0 and r.stable for r in readings)
    assert any(r.saturated and r.grams is None for r in readings)
    assert any(r.implausible for r in readings)
    assert any(r.recovered for r in readings)
    assert DeviceError("HX711_NOT_FOUND") in msgs
    acks = [m for m in msgs if isinstance(m, Ack)]
    assert Ack("TARE", False, "NOT_STABLE") in acks
    cal = next(a for a in acks if a.command == "CAL" and a.ok)
    assert cal.data["scale"] == 420.0 and cal.data["points"] == 1
    assert any(a.err == "UNKNOWN_COMMAND" for a in acks)


def test_python_emulator_speaks_the_same_formats() -> None:
    emu = FirmwareEmulator(SimulatedScale(seed=0, noise_g=0.0, bowl_g=500.0))
    vector = {type(parse_line(x)) for x in (FIX / "firmware_lines.txt").read_text().splitlines()}
    lines = [emu.hello(), *(emu.sample(i * 0.1, i * 100) or "" for i in range(10))]
    lines += [emu.command(c) or "" for c in ("PING", "GET_CAL", "TARE", "FROB", "CAL:x")]
    got = {type(parse_line(x)) for x in lines}
    assert got <= vector and Garbage not in got
    assert parse_line(emu.command("FROB") or "") == Ack("NONE", False, "UNKNOWN_COMMAND")


@pytest.mark.parametrize(
    "line",
    [
        b"ets Jun  8 2016 00:22:57\r\n",
        "",
        "{not json",
        "[1,2]",
        '{"t":1}',
        "{" + "x" * 300 + "}",
        '{"t":"a","raw":1,"g":2}',
    ],
)
def test_garbage_never_raises(line: str | bytes) -> None:
    assert isinstance(parse_line(line), Garbage)


def test_cal_command_range() -> None:
    assert cal_command(500) == "CAL:500"
    assert cal_command(499.5) == "CAL:499.5"
    with pytest.raises(ValueError):
        cal_command(5)


# --- processing stages --------------------------------------------------------------------
def test_median_ema_rejects_spike_and_follows_steps() -> None:
    f = MedianEma()
    for _ in range(5):
        f.update(100.0)
    assert f.update(900.0) == pytest.approx(100.0)  # one spike: the median holds
    for _ in range(3):
        v = f.update(200.0)
    assert v == pytest.approx(200.0)  # a real step passes through without EMA lag


def test_stability_needs_both_range_and_std() -> None:
    st = Stability()
    t = 0.0
    for i in range(10):  # a slow ramp: 0.2 g per sample
        stable = st.update(t, i * 0.2)
        t += 0.1
    assert not stable or st.std <= st.p.std_g
    st.band_g = 0.6
    st.reset()
    out = [st.update(i * 0.1, i * 0.2) for i in range(10)]
    assert not out[-1]  # trickle of 2 g/s into a small target is not "stable"


def test_drift_compensator_absorbs_slow_change_only() -> None:
    d = DriftCompensator()
    for i in range(101):  # 10 s at 0.01 g/s, stable throughout
        d.update(i * 0.1, 100 + 0.01 * i * 0.1, stable=True)
    assert d.offset == pytest.approx(0.05, abs=0.01)  # first window is the reference
    d2 = DriftCompensator()
    for i in range(101):  # 1 g/s is a pour, never drift
        d2.update(i * 0.1, 100 + 1.0 * i * 0.1, stable=True)
    assert d2.offset == 0.0


def test_bump_detector() -> None:
    b = BumpDetector()
    b.update(0.0, 100.0, stable=True)
    assert b.update(0.1, 160.0, stable=False)
    assert not b.update(0.4, 101.0, stable=False)
    assert b.bumps == 1
    b.update(1.0, 101.0, stable=True)
    assert b.update(1.1, 140.0, stable=False)
    assert not b.update(2.2, 140.0, stable=False)  # stayed: a real change
    assert b.bumps == 1


def test_slope() -> None:
    assert slope([(0, 0), (1, 2), (2, 4)]) == pytest.approx(2.0)
    assert slope([(0, 1)]) == 0.0


# --- recorded fixtures through the tracker -------------------------------------------------
def replay(
    name: str,
    target: float | None = None,
    tol: float = 5.0,
    tare_at: float = 1.5,
    params: TrackerParams | None = None,
) -> tuple[list[EventBase], WeightTracker, RecordedScaleSource]:
    src = RecordedScaleSource(FIX / f"{name}.jsonl")
    tr = WeightTracker(params or TrackerParams.for_hx711())
    events: list[EventBase] = []

    async def go() -> None:
        started = False
        async for r in src.readings():
            if not started and r.t >= tare_at:
                tr.tare()
                if target is not None:
                    tr.start(target, tol)
                started = True
            events.extend(tr.update(r))

    asyncio.run(go())
    return events, tr, src


def of(events: list[EventBase], kind: type[EventBase]) -> list[EventBase]:
    return [e for e in events if isinstance(e, kind)]


def test_fixture_pour_reaches_target_with_rate_and_eta() -> None:
    ev, _tr, _ = replay("pour_500g", target=500)
    hit = of(ev, TargetReached)
    assert len(hit) == 1 and abs(hit[0].grams - 500) <= 5  # type: ignore[attr-defined]
    assert not of(ev, Overshoot)
    prog = [e for e in of(ev, PourProgress) if e.rate_g_s and e.rate_g_s > 20]  # type: ignore[attr-defined]
    assert prog, "pour rate reported"
    assert any(p.eta_s is not None and p.eta_s > 0 for p in prog)  # type: ignore[attr-defined]
    assert all(abs(p.rate_g_s - 40) < 12 for p in prog[2:-2])  # type: ignore[attr-defined]


def test_fixture_drift_is_compensated() -> None:
    # Tare after the pour, then 166 s of 0.01 g/s drift.
    _, tr, _ = replay("drift", tare_at=14.0)
    p = TrackerParams.for_hx711()
    _, raw_tr, _ = replay(
        "drift", tare_at=14.0, params=replace(p, drift=DriftParams(enabled=False))
    )
    assert raw_tr.net is not None and raw_tr.net > 1.4  # uncompensated: about 1.7 g
    assert tr.net is not None and abs(tr.net) < 0.6


def test_fixture_bump_is_not_an_overshoot() -> None:
    ev, tr, _ = replay("bump", target=200, tol=5)
    assert len(of(ev, TargetReached)) == 1
    assert not of(ev, Overshoot)
    assert tr.bump.bumps >= 1


def test_fixture_lift_is_not_a_pour() -> None:
    ev, _tr, _ = replay("lift", target=100, tol=5)
    kinds = [type(e) for e in ev]
    assert BowlLifted in kinds and BowlReplaced in kinds
    rep = of(ev, BowlReplaced)[0]
    assert abs(rep.grams - 100) < 3  # type: ignore[attr-defined]
    after = ev[kinds.index(BowlReplaced) + 1 :]
    assert not of(after, Overshoot) and not of(after, PourProgress)


def test_fixture_disconnect_mid_pour() -> None:
    ev, _tr, _ = replay("disconnect", target=300, tol=5)
    kinds = [type(e) for e in ev]
    assert kinds.count(ScaleDisconnected) == 1 and kinds.count(ScaleReconnected) == 1
    assert kinds.index(ScaleDisconnected) < kinds.index(ScaleReconnected)
    hit = of(ev, TargetReached)
    assert hit and kinds.index(TargetReached) > kinds.index(ScaleReconnected)


def test_fixture_missing_hx711_and_saturation() -> None:
    ev, tr, src = replay("hx711_missing")
    assert src.errors == ["HX711_NOT_FOUND"]
    kinds = [type(e) for e in ev]
    assert ScaleDisconnected in kinds and ScaleReconnected in kinds
    assert tr.discarded >= 1  # the saturated sample


def test_engine_scenario_with_hx711_tuning() -> None:
    sc = load_scenario(ROOT / "data" / "scenarios" / "16_cookies_end_to_end.yaml")
    res = run_scenario(sc.model_copy(update={"tracker": "hx711"}))
    assert res.passed, res.failures


# --- SerialScale against the emulator ------------------------------------------------------
def test_candidate_ports_prefer_known_bridges() -> None:
    ports = [
        PortInfo("/dev/ttyS0"),
        PortInfo("/dev/ttyACM3", 0x2341, 0x0043),
        PortInfo("/dev/ttyUSB1", 0x10C4, 0xEA60),
    ]
    assert candidate_ports(ports) == ["/dev/ttyUSB1", "/dev/ttyACM3"]


def fast_scale(port: EmulatorPort, clock: RealClock, **kw: object) -> SerialScale:
    return SerialScale(
        clock,
        opener=port.open,
        list_ports=port.ports,
        heartbeat_s=0.05,
        dead_after_s=0.3,
        handshake_s=0.5,
        backoff_s=(0.05, 0.1),
        command_timeout_s=0.5,
        **kw,  # type: ignore[arg-type]
    )


async def collect(scale: SerialScale, seconds: float) -> list[ScaleReading]:
    out: list[ScaleReading] = []

    async def go() -> None:
        async for r in scale.readings():
            out.append(r)

    task = asyncio.create_task(go())
    await asyncio.sleep(seconds)
    await scale.close()
    task.cancel()
    return out


async def test_serial_autodetect_handshake_and_commands() -> None:
    clock = RealClock()
    sim = SimulatedScale(seed=2, bowl_g=0.0, noise_g=0.05)
    port = EmulatorPort(FirmwareEmulator(sim), clock, rate_hz=50)
    statuses: list[SourceStatus] = []
    scale = fast_scale(port, clock, on_status=statuses.append)

    async def go() -> list[ScaleReading]:
        out = []
        async for r in scale.readings():
            out.append(r)
        return out

    task = asyncio.create_task(go())
    await asyncio.sleep(0.4)
    assert scale.connected and scale.connected_port == "/dev/ttyUSB0"
    assert scale.hello is not None and scale.garbage_lines == 2  # ROM boot noise
    assert (await scale.ping()).ok
    tare = await scale.tare()
    assert tare.ok, tare
    sim.pour(clock.monotonic(), 500, rate=1e6)
    await asyncio.sleep(0.4)
    cal = await scale.calibrate(500)
    assert cal.ok and cal.data["scale"] == pytest.approx(420, rel=0.01)
    bad = await scale.command("FROB")
    assert not bad.ok and bad.err == "TIMEOUT"  # replies "NONE", which no request matches
    await scale.close()
    readings = await task
    grams = [r.grams for r in readings if r.grams is not None]
    assert grams and abs(grams[-1] - 500) < 1
    assert statuses[0].connected and not statuses[-1].connected
    assert "TARE" in port.written and "CAL:500" in port.written


async def test_serial_unplug_heartbeats_and_reconnect() -> None:
    clock = RealClock()
    sim = SimulatedScale(seed=3, bowl_g=300.0, noise_g=0.05)
    port = EmulatorPort(FirmwareEmulator(sim), clock, rate_hz=50)
    scale = fast_scale(port, clock)
    tr = WeightTracker(TrackerParams(disconnect_after_s=0.2))
    events: list[EventBase] = []

    async def go() -> None:
        await feed_tracker(scale, tr, events.append)

    task = asyncio.create_task(go())
    await asyncio.sleep(0.4)
    port.unplug()
    await asyncio.sleep(0.6)
    assert not scale.connected
    port.plug()
    await asyncio.sleep(0.8)
    assert scale.connected and scale.reconnects == 1 and port.opens == 2
    await scale.close()
    task.cancel()
    kinds = [type(e) for e in events]
    assert ScaleDisconnected in kinds and ScaleReconnected in kinds


async def test_serial_no_port_found_keeps_heartbeating() -> None:
    clock = RealClock()
    port = EmulatorPort(FirmwareEmulator(SimulatedScale()), clock)
    port.plugged = False
    scale = fast_scale(port, clock)
    rs = await collect(scale, 0.3)
    assert rs and all(r.grams is None for r in rs)
    assert (await scale.tare()).err == "NOT_CONNECTED"


async def test_serial_silent_device_is_dropped() -> None:
    clock = RealClock()
    sim = SimulatedScale(seed=4)
    emu = FirmwareEmulator(sim, hx711_missing=[(0.0, 1e9)])
    port = EmulatorPort(emu, clock, rate_hz=50)
    scale = fast_scale(port, clock)
    await collect(scale, 0.8)
    assert "HX711_NOT_FOUND" in scale.device_errors
    assert port.opens >= 2  # silence past dead_after_s -> reopen


async def test_simulated_source_and_ble_stub() -> None:
    clock = RealClock()
    sim = SimulatedScale(seed=5, bowl_g=200.0, noise_g=0.0)
    src = SimulatedScaleSource(sim, clock, rate_hz=100)
    assert (await src.tare()).ok
    got: list[ScaleReading] = []

    async def go() -> None:
        async for r in src.readings():
            got.append(r)
            if len(got) >= 5:
                await src.close()

    await asyncio.wait_for(go(), 2)
    assert all(abs(r.grams or 0) < 0.01 for r in got)
    with pytest.raises(NotImplementedError):
        BleScale().readings()


def test_cli_monitor_sim_records_lines(tmp_path: Path) -> None:
    from app.sensors.cli import main

    rec = tmp_path / "rec.jsonl"
    buf = io.StringIO()
    with redirect_stdout(buf):
        main(["monitor", "--sim", "--seconds", "1.2", "--record", str(rec)])
    out = buf.getvalue()
    assert "gross" in out and "net" in out
    rows = rec.read_text().splitlines()
    assert len(rows) >= 5
    # The recording replays through RecordedScaleSource.
    src = RecordedScaleSource(rec)

    async def count() -> int:
        return len([r async for r in src.readings() if r.grams is not None])

    assert asyncio.run(count()) >= 5
