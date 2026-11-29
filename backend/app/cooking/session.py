"""``CookingSession``: one engine session for the product UI.

Voice (``/ws/voice?cook_session=...``), buttons (``command``) and sensors all feed the same
engine runtime, and the session log (JSONL v3, with sensor signals) is written to
``Settings.session_log_dir``.

Modes:
- **sim**: the simulation harness (``Simulation``) on a fake clock paced against real time
  (``speed`` × real time). An **autopilot** plays the cook's hands: it holds up the expected
  container, pours the target, and mixes. ``autopilot="full"`` also says "done" when the step
  waits for a confirmation (demos and end-to-end tests). Everything is labelled simulated.
- **hardware**: ``LiveSession`` (real scale over serial, webcam) on the real clock.

Reduced capabilities: no scale -> the engine is told the scale is disconnected (weight steps are
confirmed by voice, and it says why); no camera -> camera lost (containers by voice, mixing by
time). Both are announced by the engine's normal templates.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, TextIO

from app.dashboard.feed import DashboardFeed
from app.domain.actions import (
    Action,
    EndSession,
    ExpectContainer,
    Speak,
    StartMixingDetection,
    StartWeightTracking,
)
from app.domain.events import CameraLost, EventBase, ScaleDisconnected, SessionStarted
from app.domain.recipe import Recipe
from app.engine.config import EngineConfig
from app.engine.flow import current_plan
from app.engine.state import EngineState, MixPhase, Status, WeightPhase
from app.fusion.signals import SignalLogger
from app.runtime import SessionRuntime
from app.scenarios.simulation import Simulation
from app.storage.session_log import SessionLogWriter
from app.voice.intents import to_command

log = logging.getLogger(__name__)
Send = Callable[[dict[str, Any]], Awaitable[None]]
Mode = Literal["sim", "hardware"]
Autopilot = Literal["off", "hands", "full"]


@dataclass(frozen=True)
class Capabilities:
    """What the session may use."""

    scale: bool = True
    camera: bool = True
    voice: bool = True


@dataclass
class Caption:
    """One line for the on-screen transcript."""

    t: float
    who: Literal["assistant", "you"]
    text: str


@dataclass
class _Plan:
    at: float
    fn: Callable[[], None]
    key: str = ""


class CookingSession:
    """A live cooking session (see the module docstring)."""

    def __init__(
        self,
        session_id: str,
        recipe: Recipe,
        *,
        mode: Mode = "sim",
        capabilities: Capabilities | None = None,
        log_path: Path | None = None,
        autopilot: Autopilot = "hands",
        speed: float = 1.0,
        config: EngineConfig | None = None,
        hardware: Any | None = None,
        fast_timers: bool = False,
    ) -> None:
        self.id = session_id
        self.recipe = recipe
        self.mode = mode
        self.caps = capabilities or Capabilities()
        #: Voice settings for a voice connection joining this session (the user's preferences).
        self.voice_overrides: dict[str, Any] = {}
        self.autopilot = autopilot if mode == "sim" else "off"
        self.speed = max(0.0, speed)
        #: Skip real-time waiting while the step is only waiting for a timer (demos, tests).
        self.fast_timers = fast_timers
        self.feed = DashboardFeed()
        self.captions: deque[Caption] = deque(maxlen=200)
        self.ended = False
        self.end_reason = ""
        self.log_path = log_path
        self._log: TextIO | None = None
        self._task: asyncio.Task[None] | None = None
        self._plans: list[_Plan] = []
        self._subscribers: list[Send] = []
        self._pending: list[EventBase] = []
        cfg = config or EngineConfig()
        writer = None
        if log_path is not None:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            self._log = log_path.open("w")
            writer = SessionLogWriter(
                self._log,
                recipe,
                cfg,
                meta={"session": session_id, "mode": mode, "capabilities": self.caps.__dict__},
            )
        self.sim: Simulation | None = None
        self.live = hardware
        if mode == "sim":
            self.sim = Simulation(recipe, config=cfg, recorder=writer, signals=writer is not None)
            sink = writer.record_signal if writer else None
            self.sim.fusion.signals = SignalLogger(self._tee_signal(sink))
            self.runtime: SessionRuntime = self.sim.runtime
        else:
            assert hardware is not None, "hardware mode needs a LiveSession"
            self.runtime = hardware.runtime
            self.feed = hardware.feed
        self.runtime.listeners.append(self._on_action)

    # --- clocks and posting ---------------------------------------------------------------
    @property
    def now(self) -> float:
        """Session clock time (simulated seconds in sim mode)."""
        return self.sim.now if self.sim else self.runtime.clock.monotonic()

    def _tee_signal(self, sink: Callable[[float, str, dict[str, Any]], None] | None):  # type: ignore[no-untyped-def]
        def tee(t: float, name: str, data: dict[str, Any]) -> None:
            if sink:
                sink(t, name, data)
            self.feed.on_signal(t, name, data)

        return tee

    def post_event(self, ev: EventBase) -> None:
        """Queue an event (voice, buttons) for the engine's next tick."""
        if self.sim is not None:
            self.sim.inject(self.sim.now, ev)
        else:
            self.runtime.post(ev)

    def command(self, text: str) -> None:
        """A typed command or a button ("done", "next", "repeat", "pause"...)."""
        mapped = {"next": "done", "resume": "resume"}.get(text.strip().lower(), text)
        self.on_heard(text, button=True)
        self.post_event(to_command(mapped))

    def on_heard(self, text: str, button: bool = False) -> None:
        """What the user said (or pressed), for captions."""
        self.captions.append(Caption(round(self.now, 1), "you", f"[{text}]" if button else text))

    # --- engine actions -------------------------------------------------------------------
    def _on_action(self, t: float, a: Action) -> None:
        if isinstance(a, Speak):
            self.captions.append(Caption(round(self.now, 1), "assistant", a.text))
        self.feed.on_action(t, a)
        if isinstance(a, EndSession):
            self.ended = True
            self.end_reason = a.reason
        if self.autopilot != "off" and self.sim is not None:
            self._autopilot(a)

    def _later(self, dt: float, fn: Callable[[], None], key: str = "") -> None:
        if key and any(p.key == key for p in self._plans):
            return
        self._plans.append(_Plan(self.now + dt, fn, key))

    def _autopilot(self, a: Action) -> None:
        """Simulated hands: react to what the engine asks for."""
        sim = self.sim
        assert sim is not None
        if isinstance(a, ExpectContainer) and a.tag_id is not None and self.caps.camera:
            tag = a.tag_id
            self._later(1.0, lambda: sim.camera.show(tag, sim.now, 2.0))
        elif isinstance(a, StartWeightTracking) and self.caps.scale:
            target = a.target_grams
            self._later(1.0, lambda: sim.scale.pour(sim.now, target, rate=max(25.0, target / 4)))
        elif isinstance(a, StartMixingDetection) and self.caps.camera:
            dur = a.min_seconds + 20
            self._later(1.0, lambda: sim.camera.mix(sim.now, dur, 3.0))

    def _needs_confirmation(self, s: EngineState) -> bool:
        if s.status is not Status.RUNNING or s.hold is not None:
            return False
        plan = current_plan(s)
        if plan.has("voice_confirm") and "voice_confirm" not in s.satisfied:
            return True
        if s.mix_phase is MixPhase.FALLBACK:
            return True
        if s.weight_phase is WeightPhase.AWAIT_CONTAINER and not self.caps.camera:
            return True
        return (
            s.weight_phase in (WeightPhase.POURING, WeightPhase.AWAIT_CONTAINER)
            and not s.scale_connected
        )

    def _only_timer_waiting(self, s: EngineState) -> bool:
        if self._plans:
            return False
        if s.status is Status.FINISHING:
            return True  # all steps done, only a parallel timer (the oven) is running
        if s.status is not Status.RUNNING or not s.timers:
            return False
        plan = current_plan(s)
        return (
            plan.has("timer_elapsed") and not plan.has("voice_confirm") and s.weight_phase is None
        )

    # --- run loop -------------------------------------------------------------------------
    async def start(self) -> None:
        """Start the session (non-blocking)."""
        if self._task is None:
            self._task = asyncio.get_running_loop().create_task(self._run())

    async def _run(self) -> None:
        try:
            if self.sim is not None:
                await self._run_sim()
            else:
                await self._run_live()
        except Exception:
            log.exception("cooking session %s failed", self.id)
            self.ended, self.end_reason = True, "error"
        finally:
            await self._broadcast(self.snapshot())
            await self._broadcast({"type": "ended", "reason": self.end_reason})
            self._close_log()

    async def _run_sim(self) -> None:
        sim = self.sim
        assert sim is not None
        async with sim:
            await sim.post_now(SessionStarted(source="user", recipe_id=self.recipe.id))
            if not self.caps.scale:
                sim.inject(sim.now, ScaleDisconnected(source="scale"))
                sim.scale.disconnect(0.0)
            if not self.caps.camera:
                sim.inject(sim.now, CameraLost(source="vision"))
                sim.camera.lose(0.0, 1e9)
            next_push = 0.0
            confirm_due: float | None = None
            while not self.ended:
                await sim.step_tick()
                t = sim.now
                for p in [p for p in self._plans if p.at <= t]:
                    self._plans.remove(p)
                    p.fn()
                if self.autopilot == "full":
                    if self._needs_confirmation(sim.runtime.state):
                        confirm_due = confirm_due if confirm_due is not None else t + 2.5
                        if t >= confirm_due:
                            confirm_due = None
                            self.on_heard("done (autopilot)")
                            sim.inject(t, to_command("done"))
                    else:
                        confirm_due = None
                if t >= next_push:
                    next_push = t + 0.2
                    await self._broadcast(self.snapshot())
                if sim.runtime.ended:
                    self.ended, self.end_reason = True, self.end_reason or "completed"
                idle = self.fast_timers and self._only_timer_waiting(sim.runtime.state)
                await asyncio.sleep(sim.tick / self.speed if self.speed > 0 and not idle else 0)

    async def _run_live(self) -> None:
        async def send(msg: dict[str, Any]) -> None:
            if msg.get("type") == "snapshot":
                await self._broadcast(self.snapshot())
            elif msg.get("type") == "preview":
                await self._broadcast(msg)

        assert self.live is not None
        await self.live.run(send, until=lambda: self.ended)

    async def stop(self, reason: str = "user") -> None:
        """End the session (the engine log is kept)."""
        if not self.ended:
            self.ended, self.end_reason = True, reason
        if self._task is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._task, 5)
        self._close_log()

    def _close_log(self) -> None:
        if self._log is not None:
            self._log.close()
            self._log = None

    # --- UI -------------------------------------------------------------------------------
    def subscribe(self, send: Send) -> Callable[[], None]:
        """Receive snapshots; returns an unsubscribe function."""
        self._subscribers.append(send)
        return lambda: self._subscribers.remove(send) if send in self._subscribers else None

    async def _broadcast(self, msg: dict[str, Any]) -> None:
        for send in list(self._subscribers):
            try:
                await send(msg)
            except Exception:
                with contextlib.suppress(ValueError):
                    self._subscribers.remove(send)

    def detections(self) -> list[dict[str, Any]]:
        """Boxes for the camera overlay (normalized 0..1)."""
        if self.sim is not None:
            t = self.sim.now
            reg = self.sim.fusion.recognizer
            out = []
            for k, show in enumerate(
                s for s in self.sim.camera.tags if s.start <= t < s.start + s.duration
            ):
                label = reg.registry.label(show.tag_id) if reg else str(show.tag_id)
                out.append(
                    {
                        "label": label,
                        "tag": show.tag_id,
                        "simulated": True,
                        "presented": bool(reg and reg.presented == show.tag_id),
                        "box": [0.36 + 0.3 * k, 0.28, 0.26, 0.34],
                    }
                )
            return out
        rec = getattr(self.live, "recognizer", None)
        if rec is None:
            return []
        return [
            {
                "label": rec.registry.label(d.id),
                "tag": d.id,
                "simulated": False,
                "presented": rec.presented == d.id,
                "corners": d.corners,
            }
            for d in rec.last_detections
        ]

    def snapshot(self) -> dict[str, Any]:
        """Everything the live cooking screen shows."""
        s = self.runtime.state
        base = self.feed.snapshot(self.now, s)
        weight = base["weight"]
        target = weight.get("target")
        net = weight.get("net")
        base.update(
            {
                "session_id": self.id,
                "mode": self.mode,
                "simulated": self.mode == "sim",
                "capabilities": self.caps.__dict__,
                "ended": self.ended,
                "end_reason": self.end_reason,
                "left_to_add": round(max(0.0, target - net), 1)
                if target and net is not None
                else None,
                "steps": [
                    {
                        "order": st.order,
                        "text": st.instruction_text,
                        "state": "done"
                        if i < s.step_index
                        else "current"
                        if i == s.step_index
                        else "todo",
                    }
                    for i, st in enumerate(self.recipe.steps)
                ],
                "timers": [
                    {
                        "id": tm.id,
                        "label": tm.label,
                        "remaining_s": max(0.0, round(tm.ends_at - self.now, 1)),
                    }
                    for tm in s.user_visible_timers()
                ],
                "captions": [c.__dict__ for c in list(self.captions)[-30:]],
                "detections": self.detections(),
                "paused": s.hold is not None,
            }
        )
        return base


@dataclass
class SessionRegistry:
    """Live sessions by id (in memory; the DB row and the log file persist)."""

    sessions: dict[str, CookingSession] = field(default_factory=dict)
    owners: dict[str, str] = field(default_factory=dict)

    def add(self, s: CookingSession, user_id: str) -> None:
        """Register a session."""
        self.sessions[s.id] = s
        self.owners[s.id] = user_id

    def get(self, sid: str, user_id: str) -> CookingSession | None:
        """A session the user owns."""
        s = self.sessions.get(sid)
        return s if s is not None and self.owners.get(sid) == user_id else None

    def has_live_hardware(self, user_id: str) -> bool:
        """True while one of the user's hardware sessions is running (it holds the scale)."""
        return any(
            s.mode == "hardware" and not s.ended and self.owners.get(sid) == user_id
            for sid, s in self.sessions.items()
        )
