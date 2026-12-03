"""Edge runtime: connects the bus, the pure engine, sensors and outputs.

All I/O lives here and below (design decision 4). The runtime:
- subscribes the engine to the bus and feeds it events one at a time, in bus order;
- executes engine actions (speech, timers via the injected Clock, tracker and detector control);
- reports every consumed event and produced action to an optional recorder (the session log).

``post()`` queues an event; ``pump()`` publishes queued events one by one, draining the bus after
each, which keeps processing strictly sequential and therefore deterministic.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from app.domain.actions import (
    Action,
    CancelTimer,
    EndSession,
    PauseTimer,
    ResumeTimer,
    Speak,
    StartMixingDetection,
    StartTimer,
    StartWeightTracking,
    StopMixingDetection,
    StopWeightTracking,
    Tare,
)
from app.domain.events import EventBase, TimerFired
from app.domain.recipe import Recipe
from app.engine.config import EngineConfig
from app.engine.machine import initial_state, step
from app.engine.state import EngineState
from app.events.bus import EventBus
from app.events.clock import Clock, TimerHandle
from app.sensors.weight_tracker import WeightTracker
from app.vision.mixing import CameraMixingDetector, HeuristicMixingDetector
from app.voice.base import SpeechOutput


class Recorder(Protocol):
    """Receives everything the engine consumes and produces (e.g. the JSONL session log)."""

    def record_event(self, event: EventBase) -> None:
        """An event the engine consumed."""

    def record_actions(self, actions: list[Action]) -> None:
        """Actions the engine produced for the last event."""


@dataclass(frozen=True)
class TraceItem:
    """An action and the clock time it was produced."""

    t: float
    action: Action


class SessionRuntime:
    """Runs one cooking session."""

    def __init__(
        self,
        recipe: Recipe,
        clock: Clock,
        bus: EventBus,
        *,
        config: EngineConfig | None = None,
        speech: SpeechOutput | None = None,
        tracker: WeightTracker | None = None,
        mixing: HeuristicMixingDetector | CameraMixingDetector | None = None,
        recorder: Recorder | None = None,
        on_action: Callable[[float, Action], None] | None = None,
    ) -> None:
        self.clock = clock
        self.bus = bus
        self.state: EngineState = initial_state(recipe, config)
        self.speech = speech
        self.tracker = tracker
        self.mixing = mixing
        self.recorder = recorder
        self.on_action = on_action
        #: Extra action observers (voice, autopilot, UI feeds); called after ``on_action``.
        self.listeners: list[Callable[[float, Action], None]] = []
        self.trace: list[TraceItem] = []
        self.ended = False
        self._timers: dict[str, TimerHandle] = {}
        self._outbox: list[EventBase] = []
        self._pump_task: asyncio.Task[None] | None = None
        self.auto_pump = False
        bus.subscribe(self._on_event, name="engine")

    # --- input -----------------------------------------------------------------------
    def post(self, event: EventBase) -> None:
        """Stamp ``event`` with the clock (if unstamped) and queue it for the engine."""
        self._outbox.append(self.bus.stamp(event))
        if self.auto_pump and (self._pump_task is None or self._pump_task.done()):
            self._pump_task = asyncio.get_running_loop().create_task(self.pump())

    async def pump(self) -> None:
        """Publish queued events one at a time until none remain."""
        while self._outbox:
            ev = self._outbox.pop(0)
            await self.bus.publish(ev)
            await self.bus.drain()

    # --- engine ----------------------------------------------------------------------
    def _on_event(self, event: EventBase) -> None:
        if self.recorder:
            self.recorder.record_event(event)
        self.state, actions = step(self.state, event)
        if self.recorder:
            self.recorder.record_actions(actions)
        for a in actions:
            self._execute(a, event.ts_mono)

    def _fire(self, timer_id: str, label: str) -> None:
        self._timers.pop(timer_id, None)
        self.post(TimerFired(source="timer", timer_id=timer_id, label=label))

    def _execute(self, a: Action, event_t: float) -> None:
        t = self.clock.monotonic()
        self.trace.append(TraceItem(t, a))
        if self.on_action:
            self.on_action(t, a)
        for fn in self.listeners:
            fn(t, a)
        if isinstance(a, Speak):
            if self.speech:
                self.speech.say(a, t)
        elif isinstance(a, StartTimer):
            old = self._timers.pop(a.timer_id, None)
            if old:
                old.cancel()
            tid, label = a.timer_id, a.label
            # Schedule relative to the triggering event so engine and runtime agree on the deadline.
            delay = a.seconds - max(0.0, t - event_t)
            self._timers[tid] = self.clock.call_later(delay, lambda: self._fire(tid, label))
        elif isinstance(a, ResumeTimer):
            old = self._timers.pop(a.timer_id, None)
            if old:
                old.cancel()
            tid, label = a.timer_id, a.label
            delay = a.seconds - max(0.0, t - event_t)
            self._timers[tid] = self.clock.call_later(delay, lambda: self._fire(tid, label))
        elif isinstance(a, (CancelTimer, PauseTimer)):
            # A paused timer keeps no deadline here; the engine holds what is left.
            h = self._timers.pop(a.timer_id, None)
            if h:
                h.cancel()
        elif isinstance(a, Tare):
            if self.tracker:
                self.tracker.tare()
        elif isinstance(a, StartWeightTracking):
            if self.tracker:
                self.tracker.start(a.target_grams, a.tolerance_g)
        elif isinstance(a, StopWeightTracking):
            if self.tracker:
                self.tracker.stop()
        elif isinstance(a, StartMixingDetection):
            if self.mixing:
                self.mixing.arm(a.min_seconds, a.max_seconds, a.detector)
        elif isinstance(a, StopMixingDetection):
            if self.mixing:
                self.mixing.disarm()
        elif isinstance(a, EndSession):
            self.ended = True
            for h in self._timers.values():
                h.cancel()
            self._timers.clear()
        # ShowStep, ExpectContainer, LogNote: recorded in the trace / log only.

    def running_timer_ids(self) -> list[str]:
        """Timers the runtime has scheduled (for tests)."""
        return sorted(self._timers)
