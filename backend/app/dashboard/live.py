"""``LiveSession``: a cooking session on real sensors (or their stand-ins), on the real clock.

This is the hardware integration path:

    scale  : SerialScale (ESP32 + HX711), or the firmware emulator, or SimulatedScaleSource
    camera : WebcamSource / BrowserStreamSource / VideoFileSource, or none
        -> VisionPipeline [ContainerRecognizer, CameraMixingDetector]
    both   -> SensorFusion (race rules, signal log) -> SessionRuntime (engine) -> speech

Voice is separate (``/ws/voice`` runs its own engine session); here commands arrive as text
(``command``), e.g. from the dashboard's buttons. Every sensor signal is written to the session
log when one is given, so a hardware session can be replayed and re-derived later.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from typing import Any, TextIO

from app.dashboard.feed import DashboardFeed
from app.domain.actions import Action
from app.domain.events import SessionStarted
from app.domain.recipe import Recipe
from app.engine.config import EngineConfig
from app.events.bus import EventBus
from app.events.clock import Clock
from app.fusion.hub import SensorFusion
from app.runtime import SessionRuntime
from app.sensors.source import ScaleSource
from app.sensors.weight_tracker import TrackerParams, WeightTracker
from app.storage.session_log import SessionLogWriter
from app.vision.camera import CameraSource
from app.vision.markers import ContainerRecognizer, ContainerRegistry, RecognizerParams
from app.vision.markers_cli import draw_detections
from app.vision.mixing import CameraMixingDetector
from app.vision.mixing_features import draw_overlay
from app.vision.pipeline import AdaptiveRate, FrameResult, VisionPipeline
from app.voice.base import SpeechOutput
from app.voice.intents import to_command

Send = Callable[[dict[str, Any]], Awaitable[None]]


class LiveSession:
    """Real-time session wiring real sources through fusion into the engine."""

    def __init__(
        self,
        recipe: Recipe,
        clock: Clock,
        scale: ScaleSource,
        camera: CameraSource | None = None,
        *,
        tracker_params: TrackerParams | None = None,
        log: TextIO | None = None,
        speech: SpeechOutput | None = None,
        feed: DashboardFeed | None = None,
        preview_every_s: float = 0.5,
        config: EngineConfig | None = None,
        registry: ContainerRegistry | None = None,
        log_meta: dict[str, Any] | None = None,
    ) -> None:
        self.recipe = recipe
        self.clock = clock
        self.scale = scale
        self.camera = camera
        self.feed = feed or DashboardFeed()
        config = config or EngineConfig()
        self.config = config
        self.writer = (
            SessionLogWriter(log, recipe, config, meta={"source": "live", **(log_meta or {})})
            if log
            else None
        )
        self.bus = EventBus(clock)
        self.tracker = WeightTracker(tracker_params or TrackerParams.for_hx711())
        self.recognizer = ContainerRecognizer(
            registry or ContainerRegistry.from_recipe(recipe, base=ContainerRegistry.from_file()),
            RecognizerParams.from_env(),
        )
        self.mixing = CameraMixingDetector()
        self.rate = AdaptiveRate()
        self.runtime = SessionRuntime(
            recipe,
            clock,
            self.bus,
            config=config,
            speech=speech,
            tracker=self.tracker,
            mixing=self.mixing,
            recorder=self.writer,
        )
        self.runtime.auto_pump = True

        def signals(t: float, name: str, data: dict[str, Any]) -> None:
            if self.writer:
                self.writer.record_signal(t, name, data)
            self.feed.on_signal(t, name, data)

        self.fusion = SensorFusion(
            self.runtime.post,
            tracker=self.tracker,
            recognizer=self.recognizer,
            mixing=self.mixing,
            rate=self.rate,
            signals=signals,
        )

        def on_action(t: float, a: Action) -> None:
            self.fusion.on_action(t, a)
            self.feed.on_action(t, a)

        self.runtime.on_action = on_action
        self.preview_every_s = preview_every_s
        self.frame_size: tuple[int, int] | None = None
        self.quality: dict[str, Any] | None = None
        #: The simulated scale when no hardware scale is used (set by the session builder).
        self.sim_scale: Any = None
        self._last_preview = -1e9
        self.pipeline: VisionPipeline | None = None
        if camera is not None:
            self.pipeline = VisionPipeline(
                camera,
                clock,
                [self.recognizer, self.mixing],
                post=lambda e: None,
                rate=self.rate,
                on_result=self._on_frame,
                on_status=lambda ok: self.fusion.on_camera_status(ok, clock.monotonic()),
            )

    def _on_frame(self, res: FrameResult) -> None:
        self.frame_size = res.frame.size
        q = self.recognizer.detector.last_quality
        self.quality = q.as_dict() if q is not None else None
        self.fusion.on_frame_result(res)
        if res.frame.t - self._last_preview >= self.preview_every_s:
            self._last_preview = res.frame.t
            img = draw_detections(
                res.frame.image,
                self.recognizer.last_detections,
                self.recognizer.registry,
                self.recognizer.presented,
            )
            if self.mixing.armed:
                img = draw_overlay(img, self.mixing.extractor.roi, self.mixing.last, "MIXING")
            self.feed.set_preview(res.frame.t, img)

    def command(self, text: str) -> None:
        """A typed or button command ("start", "done", "skip", ...)."""
        self.runtime.post(to_command(text))

    async def _scale_loop(self) -> None:
        async for r in self.scale.readings():
            self.fusion.on_scale_reading(r)

    async def run(
        self,
        send: Send | None = None,
        snapshot_hz: float = 5.0,
        until: Callable[[], bool] | None = None,
    ) -> None:
        """Run until the session ends (or ``until()`` is true), streaming to ``send``."""
        await self.bus.start()
        tasks = [asyncio.create_task(self._scale_loop())]
        if self.pipeline is not None:
            tasks.append(asyncio.create_task(self.pipeline.run()))
        self.runtime.post(SessionStarted(source="user", recipe_id=self.recipe.id))
        try:
            while not self.runtime.ended and not (until and until()):
                await asyncio.sleep(1.0 / snapshot_hz)
                if send is not None:
                    t = self.clock.monotonic()
                    if (p := self.feed.preview()) is not None:
                        await send(p)
                    await send(self.feed.snapshot(t, self.runtime.state))
            if send is not None and self.runtime.ended:
                await send({"type": "ended"})
        finally:
            await self.scale.close()
            if self.camera is not None:
                await self.camera.close()
            for task in tasks:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
            await self.bus.stop()
