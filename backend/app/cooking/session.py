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
from typing import TYPE_CHECKING, Any, Literal, TextIO

from app.dashboard.feed import DashboardFeed
from app.domain.actions import (
    Action,
    EndSession,
    ExpectContainer,
    PlaySound,
    Speak,
    StartMixingDetection,
    StartWeightTracking,
    TimerKind,
)
from app.domain.conditions import MixingDone, TimerElapsed, iter_leaves
from app.domain.events import (
    CameraLost,
    EventBase,
    Intent,
    ScaleDisconnected,
    SessionStarted,
    VoiceCommand,
)
from app.domain.recipe import Recipe, Step
from app.engine.config import EngineConfig
from app.engine.flow import current_plan
from app.engine.state import EngineState, MixPhase, Status, TimerPhase, TimerState, WeightPhase
from app.engine.templates import fmt_range
from app.fusion.signals import SignalLogger
from app.runtime import SessionRuntime
from app.scenarios.simulation import Simulation
from app.storage.session_log import SessionLogWriter
from app.voice.intents import to_command

if TYPE_CHECKING:
    from app.voice.intent_router import RouteResult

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


def _step_state(s: EngineState, index: int, step_id: str) -> str:
    """done / skipped / current / todo, from the engine's record of each step (unique ids)."""
    if s.status is Status.RUNNING and index == s.step_index:
        return "current"
    if step_id in s.completed_steps:
        return "done"
    if step_id in s.skipped_steps:
        return "skipped"
    return "todo"


def step_time_text(step: Step) -> str | None:
    """A step's time for the screen: "9 to 11 min", "20 min", "about 2 min" (mixing)."""
    leaves = list(iter_leaves(step.completion))
    for leaf in leaves:
        if isinstance(leaf, TimerElapsed):
            lo, hi = leaf.seconds, leaf.max_seconds
            if hi and lo % 60 == 0 and hi % 60 == 0:
                return f"{round(lo / 60)} to {round(hi / 60)} min"
            return f"{round(lo)} s" if lo < 60 else f"{lo / 60:g} min"
    for leaf in leaves:
        if isinstance(leaf, MixingDone) and leaf.min_seconds:
            m = leaf.min_seconds
            return f"about {round(m)} s" if m < 60 else f"about {m / 60:g} min"
    return None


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
        hardware_factory: Callable[[TextIO | None], Any] | None = None,
        fast_timers: bool = False,
    ) -> None:
        if mode != "sim" and (speed != 1 or fast_timers):
            # Simulated time is only allowed where the SIMULATED banner shows.
            raise ValueError("a real session runs on the real clock (speed 1, no fast timers)")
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
        #: Chimes played so far (the screen plays one each time this goes up).
        self.chimes = 0
        self.ended = False
        self.end_reason = ""
        self.log_path = log_path
        self._log: TextIO | None = None
        self._task: asyncio.Task[None] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._plans: list[_Plan] = []
        self._subscribers: list[Send] = []
        self._pending: list[EventBase] = []
        cfg = config or EngineConfig()
        if mode == "sim" and cfg.vision_mode == "real":
            # Everything is simulated here; the log must record the config the engine really
            # runs with (``Simulation`` makes the same change), or the log can't be replayed.
            cfg = cfg.model_copy(update={"vision_mode": "simulated"})
        self.config = cfg
        writer = None
        if log_path is not None:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            self._log = log_path.open("w")
        if log_path is not None and mode == "sim":
            assert self._log is not None
            writer = SessionLogWriter(
                self._log,
                recipe,
                cfg,
                meta={"session": session_id, "mode": mode, "capabilities": self.caps.__dict__},
            )
        self.sim: Simulation | None = None
        if hardware is None and hardware_factory is not None:
            hardware = hardware_factory(self._log)  # the live session writes the log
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
            return
        loop = self._loop
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if loop is not None and running is not loop:
            # Buttons arrive on a worker thread (sync endpoints): hand over to the session loop.
            loop.call_soon_threadsafe(self.runtime.post, ev)
        else:
            self.runtime.post(ev)

    def command(self, text: str) -> None:
        """A typed command or a button ("done", "next", "repeat", "pause"...)."""
        mapped = {"next": "done", "resume": "resume"}.get(text.strip().lower(), text)
        self.on_heard(text, button=True)
        self.post_event(to_command(mapped))

    def on_voice_routed(self, text: str, stt_confidence: float, res: RouteResult) -> None:
        """Log every final transcript next to what it was understood as (``voice_heard``
        signal line): raw text, intent, confidence, accepted or dropped, and why. This is how a
        "not understood" is diagnosed from the session log."""
        fusion = self.sim.fusion if self.sim is not None else getattr(self.live, "fusion", None)
        if fusion is None:
            return
        fusion.signals.log(
            self.now,
            "voice_heard",
            {
                "text": text,
                "stt_confidence": round(stt_confidence, 3),
                "intent": res.parsed.intent.value,
                "confidence": round(res.parsed.confidence, 3),
                "layer": res.parsed.layer,
                "accepted": res.accepted,
                "reason": res.reason,
            },
        )

    def on_heard(self, text: str, button: bool = False) -> None:
        """What the user said (or pressed), for captions."""
        self.captions.append(Caption(round(self.now, 1), "you", f"[{text}]" if button else text))

    # --- engine actions -------------------------------------------------------------------
    def _on_action(self, t: float, a: Action) -> None:
        if isinstance(a, Speak):
            self.captions.append(Caption(round(self.now, 1), "assistant", a.text))
        if isinstance(a, PlaySound):
            self.chimes += 1
        self.feed.on_action(t, a)
        if isinstance(a, EndSession):
            self.ended = True
            self.end_reason = a.reason
        if self.autopilot != "off" and self.sim is not None:
            self._autopilot(a)
        sim_scale = getattr(self.live, "sim_scale", None)
        if sim_scale is not None and isinstance(a, StartWeightTracking):
            # Simulated scale in a real-camera session: it can only start "pouring" after the
            # engine asked for weight tracking, i.e. after the container was really confirmed.
            target = a.target_grams
            clock = self.runtime.clock
            with contextlib.suppress(RuntimeError):
                asyncio.get_running_loop().call_later(
                    1.0,
                    lambda: sim_scale.pour(clock.monotonic(), target, rate=max(20.0, target / 5)),
                )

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
        if s.status is Status.BRIEFING:
            return True  # the simulated cook says "start" (or "no" when asked) after the read-out
        if s.status is not Status.RUNNING or s.hold is not None:
            return False
        plan = current_plan(s)
        if plan.has("voice_confirm") and "voice_confirm" not in s.satisfied:
            return True
        if s.timer_phase is TimerPhase.READY:
            return True  # the simulated cook says "start"
        if s.timer_phase is TimerPhase.DONE and s.step.background_timer:
            return True  # the bake time is up: the simulated cook takes the tray out, "done"
        if s.mix_phase is MixPhase.SUGGESTED and s.timer_phase is None:
            return True  # no duration: the simulated cook says "done" after the suggestion
        if s.weight_phase is WeightPhase.AWAIT_CONTAINER:
            from app.engine.handlers.weight import manual_allowed

            # Simulated hands for an untagged ingredient (or no camera): say "this is X".
            return manual_allowed(s, self.now)
        return (
            s.weight_phase in (WeightPhase.POURING, WeightPhase.AWAIT_CONTAINER)
            and not s.scale_connected
        )

    def _autopilot_confirm(self, s: EngineState, t: float) -> None:
        """Simulated user: "this is X" while a container is awaited, else "done"."""
        sim = self.sim
        assert sim is not None
        if s.weight_phase is WeightPhase.AWAIT_CONTAINER:
            ing = current_plan(s).ingredient
            name = ing.name if ing else ""
            self.on_heard(f"this is {name} (autopilot)")
            sim.inject(t, VoiceCommand(intent=Intent.OVERRIDE_CONTAINER, slot=name, source="sim"))
            return
        if s.status is Status.BRIEFING:
            word = "no" if s.briefing_asked else "start"
        else:
            word = "start" if s.timer_phase is TimerPhase.READY else "done"
        self.on_heard(f"{word} (autopilot)")
        sim.inject(t, to_command(word))

    def _only_timer_waiting(self, s: EngineState) -> bool:
        if self._plans:
            return False
        if s.status is Status.FINISHING:
            return True  # all steps done, only a parallel timer (the oven) is running
        if s.status is not Status.RUNNING or not s.timers:
            return False
        plan = current_plan(s)
        return (
            s.timer_phase is TimerPhase.RUNNING
            and not plan.has("voice_confirm")
            and s.weight_phase is None
        )

    # --- run loop -------------------------------------------------------------------------
    async def start(self) -> None:
        """Start the session (non-blocking)."""
        if self._task is None:
            self._loop = asyncio.get_running_loop()
            self._task = self._loop.create_task(self._run())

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
                    st = sim.runtime.state
                    if self._needs_confirmation(st):
                        confirm_due = confirm_due if confirm_due is not None else t + 2.5
                        if t >= confirm_due:
                            confirm_due = None
                            self._autopilot_confirm(st, t)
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
                # Simulated time: only ever in a simulated session, and shown on its banner.
                "time_scale": {
                    "speed": self.speed,
                    "fast_timers": self.fast_timers,
                    "real_time": self.mode != "sim" or (self.speed == 1 and not self.fast_timers),
                },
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
                        "state": _step_state(s, i, st.id),
                        "type": st.action_type.value,
                        "time": step_time_text(st),
                    }
                    for i, st in enumerate(self.recipe.steps)
                ],
                "timers": self._timer_lines(s),
                "step_timer": self._step_timer(s),
                "chimes": self.chimes,
                "captions": [c.__dict__ for c in list(self.captions)[-30:]],
                "detections": self.detections(),
                "paused": s.hold is not None,
                # The read-out before step 1, shown in large type with Start / Skip / Read again.
                "briefing": {
                    "text": s.last_instruction,
                    "asked": s.briefing_asked,
                }
                if s.status is Status.BRIEFING
                else None,
                **self._vision_state(s),
            }
        )
        return base

    def _timer_lines(self, s: EngineState) -> list[dict[str, Any]]:
        """The timer strip: oven and your timers, plus the bake (a background step timer),
        shown with the oven from the moment its step asks for it, started or not."""
        shown = list(s.user_visible_timers())
        bake = s.timer(f"step:{s.step.id}") if s.step.background_timer else None
        if bake is not None and bake.state is TimerState.NOT_STARTED:
            shown.append(bake)
        return [
            {
                "id": tm.id,
                "label": tm.label,
                "remaining_s": round(tm.remaining(self.now), 1),
                "paused": tm.paused,
                "state": tm.state.value,
                "step": tm.kind is TimerKind.STEP,
                "background": tm.kind is TimerKind.STEP and s.step.background_timer,
            }
            for tm in shown
        ]

    def timers_debug(self) -> dict[str, Any]:
        """Every timer the engine knows, live and past, for the ``/debug/timers`` page."""
        s = self.runtime.state
        now = self.now
        rows = []
        for tm in (*s.timers, *reversed(s.past_timers)):
            rows.append(
                {
                    "id": tm.id,
                    "label": tm.label,
                    "kind": tm.kind.value,
                    "step_id": tm.step_id,
                    "duration_s": tm.duration_s,
                    "running_s": round(tm.running_s(now), 1),
                    "remaining_s": round(tm.remaining(now), 1),
                    "state": tm.state.value,
                }
            )
        return {
            "session_id": self.id,
            "recipe": self.recipe.title,
            "step_id": s.step.id,
            "status": s.status.value,
            "now": round(now, 1),
            "clock": "simulated" if self.sim is not None else "real",
            "time_scale": {"speed": self.speed, "fast_timers": self.fast_timers},
            "ended": self.ended,
            "timers": rows,
        }

    def _step_timer(self, s: EngineState) -> dict[str, Any] | None:
        """The current step's own timer, for the Start / Pause / Resume buttons."""
        from app.engine.flow import step_duration, step_timer_id

        if s.status is not Status.RUNNING or s.timer_phase is None:
            return None
        dur = step_duration(s)
        if dur is None:
            return None
        info = s.timer(step_timer_id(s.step.id))
        rng = next(
            (
                leaf
                for leaf in current_plan(s).leaves
                if isinstance(leaf, TimerElapsed) and leaf.max_seconds is not None
            ),
            None,
        )
        return {
            "phase": s.timer_phase.value,
            "label": dur[1],
            "seconds": dur[0],
            "remaining_s": round(info.remaining(self.now), 1) if info else None,
            "range": fmt_range(rng.seconds, rng.max_seconds)
            if rng is not None and rng.max_seconds is not None
            else None,
            "checked": s.range_checked,
            "background": s.step.background_timer,
        }

    def _vision_state(self, s: EngineState) -> dict[str, Any]:
        """What the screen needs to say about identification. Never claims a detection without
        an event behind it: "confirmed" only once the engine has moved past the container."""
        from app.engine.handlers.weight import manual_allowed

        vision = self.config.vision_mode
        sim = self.sim
        rec = sim.fusion.recognizer if sim is not None else getattr(self.live, "recognizer", None)
        plan_ing = None
        if s.status is Status.RUNNING and s.weight_phase is not None:
            plan_ing = current_plan(s).ingredient
        expected = None
        if plan_ing is not None:
            expected = {"ingredient": plan_ing.name, "marker_id": plan_ing.container_tag_id}
        if s.weight_phase is WeightPhase.AWAIT_CONTAINER:
            wrong = s.last_wrong
            state = "looking"
            if (
                rec is not None
                and rec.candidate
                and rec.candidate["marker_id"] == (plan_ing.container_tag_id if plan_ing else None)
            ):
                state = "candidate"
            elif wrong is not None:
                state = "wrong"
        elif s.weight_phase is not None:
            state = "confirmed"
        else:
            state = "idle"
        cam = getattr(self.live, "camera", None)
        receiving = s.camera_ok if sim is not None else bool(cam is not None and s.camera_ok)
        fps = cam.fps_in() if cam is not None and hasattr(cam, "fps_in") else None
        return {
            "vision_mode": vision,
            "camera_simulated": vision == "simulated",
            "scale_simulated": sim is not None or getattr(self.live, "sim_scale", None) is not None,
            "expected": expected,
            "detection": {
                "state": state,
                "candidate": rec.candidate if rec is not None else None,
                "wrong": {"marker_id": s.last_wrong[0], "ingredient": s.last_wrong[1]}
                if s.last_wrong
                else None,
                "unregistered": sorted(rec.unregistered_seen)[-5:] if rec is not None else [],
            },
            "camera": {
                "receiving": receiving,
                "fps": fps,
                "frame_size": getattr(self.live, "frame_size", None),
                "quality": getattr(self.live, "quality", None),
            },
            "manual_allowed": manual_allowed(s, self.now),
        }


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

    async def stop_all(self, reason: str = "server_shutdown") -> None:
        """End every running session cleanly (app shutdown): their loops exit and close their
        devices and logs, instead of being cancelled mid-await when the event loop goes away."""
        await asyncio.gather(
            *(s.stop(reason) for s in self.sessions.values() if not s.ended),
            return_exceptions=True,
        )

    def of_user(self, user_id: str) -> list[CookingSession]:
        """The user's sessions, newest last."""
        return [s for sid, s in self.sessions.items() if self.owners.get(sid) == user_id]

    def has_live_hardware(self, user_id: str) -> bool:
        """True while one of the user's hardware sessions is running (it holds the scale)."""
        return any(
            s.mode == "hardware"
            and getattr(s.live, "sim_scale", None) is None
            and not s.ended
            and self.owners.get(sid) == user_id
            for sid, s in self.sessions.items()
        )
