import asyncio

import pytest

from app.domain.events import (
    EventBase,
    Intent,
    PourProgress,
    TimerFired,
    VoiceCommand,
    WeightStable,
)
from app.events.bus import EventBus, OverflowPolicy, policy_for
from app.events.clock import FakeClock, RealClock


def test_fake_clock_fires_in_order() -> None:
    c = FakeClock()
    fired: list[str] = []
    c.call_later(5, lambda: fired.append("b"))
    c.call_later(1, lambda: fired.append("a"))
    h = c.call_later(3, lambda: fired.append("x"))
    c.call_later(5, lambda: fired.append("c"))  # same deadline: insertion order
    h.cancel()
    assert c.advance(4) == 1
    assert fired == ["a"]
    c.advance(10)
    assert fired == ["a", "b", "c"]
    assert c.monotonic() == 14


def test_fake_clock_time_at_callback_is_deadline() -> None:
    c = FakeClock()
    seen: list[float] = []
    c.call_later(2.5, lambda: seen.append(c.monotonic()))
    c.advance(10)
    assert seen == [2.5]


def test_fake_clock_nested_scheduling() -> None:
    c = FakeClock()
    seen: list[float] = []

    def outer() -> None:
        c.call_later(1, lambda: seen.append(c.monotonic()))

    c.call_later(1, outer)
    c.advance(5)
    assert seen == [2]


def test_fake_clock_no_backwards() -> None:
    c = FakeClock(start=5)
    with pytest.raises(ValueError):
        c.advance_to(1)


async def test_fake_sleep() -> None:
    c = FakeClock()
    done = asyncio.Event()

    async def sleeper() -> None:
        await c.sleep(3)
        done.set()

    t = asyncio.create_task(sleeper())
    await asyncio.sleep(0)
    c.advance(2)
    await asyncio.sleep(0)
    assert not done.is_set()
    c.advance(1)
    await asyncio.wait_for(t, 1)
    assert done.is_set()


async def test_real_clock_basics() -> None:
    c = RealClock()
    a = c.monotonic()
    await c.sleep(0.001)
    assert c.monotonic() >= a
    assert c.wall() > 1e9


async def test_bus_delivers_typed_and_stamps() -> None:
    clock = FakeClock(start=7)
    bus = EventBus(clock)
    got: list[EventBase] = []
    all_got: list[EventBase] = []
    bus.subscribe(got.append, TimerFired)
    bus.subscribe(all_got.append)
    await bus.start()
    await bus.publish(TimerFired(timer_id="oven"))
    await bus.publish(VoiceCommand(intent=Intent.REPEAT))
    await bus.drain()
    assert [type(e) for e in got] == [TimerFired]
    assert len(all_got) == 2
    assert got[0].ts_mono == 7 and got[0].ts_wall == clock.wall()
    await bus.stop()


async def test_bus_keeps_existing_timestamps() -> None:
    bus = EventBus(FakeClock(start=7))
    ev = bus.stamp(TimerFired(timer_id="x", ts_mono=1.0, ts_wall=2.0))
    assert ev.ts_mono == 1.0


async def test_bad_handler_is_isolated() -> None:
    bus = EventBus(FakeClock())
    good: list[EventBase] = []

    def bad(_: EventBase) -> None:
        raise RuntimeError("boom")

    bad_sub = bus.subscribe(bad, name="bad")
    bus.subscribe(good.append)
    await bus.start()
    for i in range(3):
        await bus.publish(TimerFired(timer_id=str(i)))
    await bus.drain()
    assert len(good) == 3
    assert bad_sub.errors == 3
    # The failing worker is still alive and keeps consuming.
    await bus.publish(TimerFired(timer_id="again"))
    await bus.drain()
    assert bad_sub.errors == 4
    await bus.stop()


async def test_async_handler() -> None:
    bus = EventBus(FakeClock())
    got: list[str] = []

    async def h(e: TimerFired) -> None:
        await asyncio.sleep(0)
        got.append(e.timer_id)

    bus.subscribe(h, TimerFired)
    await bus.start()
    await bus.publish(TimerFired(timer_id="a"))
    await bus.publish(TimerFired(timer_id="b"))
    await bus.drain()
    assert got == ["a", "b"]  # FIFO per subscriber
    await bus.stop()


def test_policies() -> None:
    assert policy_for(PourProgress(grams=1, target_grams=2)) is OverflowPolicy.DROP_OLDEST
    assert policy_for(WeightStable(grams=1)) is OverflowPolicy.DROP_OLDEST
    assert policy_for(TimerFired(timer_id="x")) is OverflowPolicy.NEVER_DROP
    assert policy_for(VoiceCommand(intent=Intent.SKIP)) is OverflowPolicy.NEVER_DROP


async def test_drop_oldest_for_telemetry() -> None:
    bus = EventBus(FakeClock())
    got: list[float] = []
    sub = bus.subscribe(lambda e: got.append(e.grams), PourProgress, maxsize=2)
    # Not started: queue fills up.
    for g in range(5):
        await bus.publish(PourProgress(grams=g, target_grams=10))
    assert sub.dropped == 3
    await bus.start()
    await bus.drain()
    assert got == [3, 4]  # newest readings kept
    await bus.stop()


async def test_never_drop_applies_backpressure() -> None:
    bus = EventBus(FakeClock())
    got: list[str] = []
    sub = bus.subscribe(lambda e: got.append(e.timer_id), TimerFired, maxsize=1)
    await bus.publish(TimerFired(timer_id="0"))
    blocked = asyncio.create_task(bus.publish(TimerFired(timer_id="1")))
    await asyncio.sleep(0.01)
    assert not blocked.done()  # publisher waits; nothing dropped
    await bus.start()
    await asyncio.wait_for(blocked, 1)
    await bus.drain()
    assert got == ["0", "1"]
    assert sub.dropped == 0
    await bus.stop()


async def test_many_timer_fired_never_lost() -> None:
    bus = EventBus(FakeClock(), maxsize=4)
    got: list[str] = []
    bus.subscribe(lambda e: got.append(e.timer_id), TimerFired)
    await bus.start()
    await asyncio.gather(*(bus.publish(TimerFired(timer_id=str(i))) for i in range(100)))
    await bus.drain()
    assert sorted(got, key=int) == [str(i) for i in range(100)]
    await bus.stop()


async def test_unsubscribe() -> None:
    bus = EventBus(FakeClock())
    got: list[EventBase] = []
    sub = bus.subscribe(got.append)
    await bus.start()
    bus.unsubscribe(sub)
    await bus.publish(TimerFired(timer_id="x"))
    assert got == []
    await bus.stop()
