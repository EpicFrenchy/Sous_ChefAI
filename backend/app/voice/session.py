"""A live voice cooking session: browser audio <-> voice pipeline <-> engine <-> speech queue.

Wiring (one per browser session, survives reconnects via the transport's registry):

    mic frames -> VoicePipeline (turns, VAD, STT, intent router)
               -> VoiceCommand / QuestionAnswered events -> bus -> SessionRuntime -> engine
    engine actions -> Speak -> SpeechQueue -> TTS audio -> browser
                   -> AdjustSpeech -> SpeechQueue rate / volume
                   -> ShowStep -> "step" message;  EndSession -> "ended" message
    browser playback reports -> SpeechQueue -> TurnManager + self-hearing filter

Actions are delivered to the speech queue by a single ordered pump, so speech order always
equals engine order, including actions triggered by timers firing on the real clock.

Privacy (docs/voice_privacy.md): raw user audio is never written to disk unless
``session_recording`` is enabled. The JSONL session log (engine events/actions, transcripts
as text) is written only if ``SESSION_LOG_DIR`` is set.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any, TextIO

from app.domain.actions import Action, AdjustSpeech, EndSession, ShowStep, Speak
from app.domain.events import EventBase, SessionStarted
from app.domain.recipe import Recipe, Step
from app.engine.config import EngineConfig
from app.events.bus import EventBus
from app.events.clock import Clock
from app.runtime import SessionRuntime
from app.storage.session_log import SessionLogWriter
from app.voice.audio import F32, write_wav
from app.voice.config import VoiceSettings
from app.voice.endpointer import Utterance
from app.voice.intent_router import IntentRouter, RouteResult
from app.voice.llm_fallback import ClaudeIntentFallback
from app.voice.pipeline import VoicePipeline
from app.voice.protocol import ClientMessage, server_message
from app.voice.speech_queue import SpeechQueue
from app.voice.stt.base import SttContext, STTProvider
from app.voice.transport import Outbox
from app.voice.tts.base import TTSProvider

log = logging.getLogger(__name__)


class VoiceSession:
    """AudioConsumer that runs a whole cooking session by voice."""

    def __init__(
        self,
        outbox: Outbox,
        session_id: str,
        recipe: Recipe,
        clock: Clock,
        stt: STTProvider,
        tts: TTSProvider,
        settings: VoiceSettings | None = None,
        llm: ClaudeIntentFallback | None = None,
        log_dir: Path | None = None,
        recording_dir: Path | None = None,
        auto_start: bool = True,
        runtime: SessionRuntime | None = None,
        post_event: Callable[[EventBase], None] | None = None,
        on_heard: Callable[[str], None] | None = None,
        on_routed: Callable[[str, float, RouteResult], None] | None = None,
    ) -> None:
        self.settings = settings or VoiceSettings()
        self.outbox = outbox
        self.session_id = session_id
        self.recipe = recipe
        self.clock = clock
        self.auto_start = auto_start
        self.started = False
        self.ended = False
        self.metrics: list[tuple[str, float]] = []
        config = EngineConfig(verbosity=self.settings.verbosity)
        self._log_file: TextIO | None = None
        recorder = None
        if log_dir is not None:
            log_dir.mkdir(parents=True, exist_ok=True)
            self._log_file = (log_dir / f"{session_id}.jsonl").open("w")
            recorder = SessionLogWriter(
                self._log_file, recipe, config, meta={"session": session_id, "source": "voice"}
            )
        #: Joined to a cooking session's runtime (voice + sensors drive one engine), or our own.
        self._external = runtime is not None
        self._post_event = post_event
        self.on_heard = on_heard
        if runtime is not None:
            self.auto_start = False
            self.bus = runtime.bus
            self.runtime = runtime
            runtime.listeners.append(self._on_action)
        else:
            self.bus = EventBus(clock)
            self.runtime = SessionRuntime(
                recipe,
                clock,
                self.bus,
                config=config,
                recorder=recorder,
                on_action=self._on_action,
            )
            self.runtime.auto_pump = True
        self.speech = SpeechQueue(
            tts, outbox, clock, self.settings.voice, rate=self.settings.rate, on_metric=self._metric
        )
        self.router = IntentRouter(llm=llm, context=self._context)
        self.recording_dir = recording_dir if self.settings.session_recording else None
        self.pipeline = VoicePipeline(
            outbox,
            clock,
            self.settings,
            stt=stt,
            context=lambda: SttContext.for_step(*self._context()),
            router=self.router,
            on_events=self._on_events,
            on_utterance=self._record_utterance if self.recording_dir else None,
            speech=self.speech,
            on_routed=on_routed,
        )
        self._actions: deque[Action] = deque()
        self._action_task: asyncio.Task[None] | None = None
        self._bus_started = False

    # --- wiring ---------------------------------------------------------------------
    def _context(self) -> tuple[Recipe | None, Step | None]:
        s = self.runtime.state
        return self.recipe, (s.step if s.status.value == "running" else None)

    def _metric(self, name: str, ms: float) -> None:
        self.metrics.append((name, ms))
        task = asyncio.ensure_future(
            self.outbox.json(server_message("metrics", name=name, ms=round(ms, 1)))
        )
        self.pipeline._bg.add(task)
        task.add_done_callback(self.pipeline._bg.discard)

    def _on_action(self, t: float, action: Action) -> None:
        """Runtime callback (sync): queue for the ordered async pump."""
        self._actions.append(action)
        if self._action_task is None or self._action_task.done():
            self._action_task = asyncio.ensure_future(self._pump_actions())

    async def _pump_actions(self) -> None:
        while self._actions:
            a = self._actions.popleft()
            try:
                await self._deliver(a)
            except Exception:
                log.exception("failed to deliver %s", a.type)

    async def _deliver(self, a: Action) -> None:
        if isinstance(a, Speak):
            await self.speech.say(a)
        elif isinstance(a, AdjustSpeech):
            await self.speech.adjust(a.rate_step, a.volume_step)
        elif isinstance(a, ShowStep):
            await self.outbox.json(
                server_message("step", order=a.order, total=a.total_steps, text=a.instruction_text),
                keep=True,
            )
        elif isinstance(a, EndSession):
            self.ended = True
            await self.outbox.json(server_message("ended", reason=a.reason), keep=True)

    async def _on_events(self, events: list[EventBase], res: RouteResult, n: int) -> None:
        for ev in events:
            text = getattr(ev, "text", "") or getattr(ev, "question", "")
            if self.on_heard and text:
                self.on_heard(str(text))
            if self._post_event is not None:
                self._post_event(ev)  # the cooking session processes it on its own tick
            else:
                self.runtime.post(ev)
        if self._post_event is None:
            await self.runtime.pump()

    async def _record_utterance(self, utt: Utterance, n: int) -> None:
        """Only when session recording is enabled."""
        assert self.recording_dir is not None
        d = self.recording_dir / self.session_id
        d.mkdir(parents=True, exist_ok=True)
        write_wav(d / f"utt_{n:04d}.wav", utt.audio, 16000)

    async def _ensure_started(self) -> None:
        if not self._bus_started and not self._external:
            await self.bus.start()
            self._bus_started = True
        if self.auto_start and not self.started:
            self.started = True
            self.runtime.post(SessionStarted(source="user", recipe_id=self.recipe.id))
            await self.runtime.pump()

    async def drain(self) -> None:
        """Wait until queued actions are delivered (tests, offline runs)."""
        await self.pipeline.drain()
        await self.runtime.pump()
        while self._action_task is not None and not self._action_task.done():
            await asyncio.sleep(0.001)

    # --- AudioConsumer ----------------------------------------------------------------
    async def on_audio(self, samples: F32, t: float, muted: bool) -> None:
        """Mic frames go to the pipeline."""
        await self.pipeline.on_audio(samples, t, muted)

    async def on_message(self, msg: ClientMessage) -> None:
        """Control messages go to the pipeline (playback, ptt, settings, text, selftest)."""
        await self.pipeline.on_message(msg)

    async def on_attach(self, resumed: bool) -> None:
        """New or resumed connection."""
        await self.pipeline.on_attach(resumed)
        await self.outbox.json(
            server_message(
                "state",
                turn=self.pipeline.turns.state.value,
                duplex=self.pipeline.turns.duplex,
                ptt=self.pipeline.turns.ptt,
            )
        )
        if resumed and self.started:
            s = self.runtime.state
            await self.outbox.json(
                server_message(
                    "step",
                    order=s.step.order,
                    total=len(self.recipe.steps),
                    text=s.step.instruction_text,
                )
            )
        await self._ensure_started()

    async def close(self) -> None:
        """Session expired or ended."""
        if self._external and self._on_action in self.runtime.listeners:
            self.runtime.listeners.remove(self._on_action)
        await self.speech.close()
        await self.pipeline.close()
        if self._bus_started:
            await self.bus.stop()
        if self._log_file is not None:
            self._log_file.close()
            self._log_file = None
        with contextlib.suppress(Exception):
            if self._action_task is not None:
                self._action_task.cancel()

    def snapshot(self) -> dict[str, Any]:
        """Debug view of the session."""
        s = self.runtime.state
        return {"step": s.step.id, "status": s.status.value, "speaking": self.speech.speaking}
