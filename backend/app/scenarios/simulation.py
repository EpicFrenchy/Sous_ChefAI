"""A complete simulated kitchen: fake clock, bus, runtime, scale, camera, voice, speech.

Time advances in fixed ticks. At each tick, in this order: due timers fire, scripted voice and
raw events are posted, the scale is sampled through the weight tracker, a camera frame goes
through the ArUco and mixing detectors, and then the runtime processes everything posted. The
order is fixed and every simulator is seeded, so a run is fully deterministic.
"""

from __future__ import annotations

from types import TracebackType
from typing import Any

from app.domain.events import EventBase
from app.domain.recipe import Recipe
from app.engine.config import EngineConfig
from app.events.bus import EventBus
from app.events.clock import FakeClock
from app.fusion.hub import SensorFusion
from app.runtime import Recorder, SessionRuntime
from app.scenarios.voice_input import OfflineVoice, Transcriber
from app.sensors.sim_scale import SimulatedScale
from app.sensors.weight_tracker import TrackerParams, WeightTracker
from app.vision.aruco import ArucoContainerDetector, ContainerRegistry
from app.vision.markers import RecognizerParams
from app.vision.mixing import HeuristicMixingDetector, MixingParams
from app.vision.sim_camera import SimulatedCamera
from app.voice.intents import to_command
from app.voice.sim import RecordingSpeech, SimulatedVoice


class Simulation:
    """Wires simulators to a SessionRuntime on a FakeClock."""

    def __init__(
        self,
        recipe: Recipe,
        *,
        seed: int = 0,
        tick: float = 0.1,
        config: EngineConfig | None = None,
        scale: dict[str, Any] | None = None,
        containers: dict[int, str] | None = None,
        tracker_params: TrackerParams | None = None,
        mixing_params: MixingParams | None = None,
        recorder: Recorder | None = None,
        echo: bool = False,
        signals: bool = False,
        camera_lost_after_s: float = 2.0,
    ) -> None:
        self.recipe = recipe
        self.tick = tick
        # Everything here is simulated, including the camera: the engine is told so, and its
        # confirmations carry ``evidence="simulated"`` (manual mode stays available for tests).
        config = config or EngineConfig()
        if config.vision_mode == "real":
            config = config.model_copy(update={"vision_mode": "simulated"})
        self.clock = FakeClock()
        self.bus = EventBus(self.clock)
        self.scale = SimulatedScale(seed=seed, **(scale or {}))
        self.camera = SimulatedCamera(seed=seed + 1)
        self.voice = SimulatedVoice()
        self.tracker = WeightTracker(tracker_params)
        # The simulated camera delivers one frame per tick: confirmation needs about 0.8 s of
        # consecutive frames at that rate (8 frames at the real pipeline's 10 fps).
        rec_params = RecognizerParams(confirm_frames=max(3, round(0.8 / tick)))
        self.aruco = ArucoContainerDetector(
            ContainerRegistry.from_recipe(recipe, containers), rec_params
        )
        self.mixing = HeuristicMixingDetector(mixing_params)
        self.speech = RecordingSpeech(echo=echo)
        self.runtime = SessionRuntime(
            recipe,
            self.clock,
            self.bus,
            config=config,
            speech=self.speech,
            tracker=self.tracker,
            mixing=self.mixing,
            recorder=recorder,
        )
        sink = getattr(recorder, "record_signal", None) if signals else None
        #: All sensor signals pass through the same fusion layer as on real hardware.
        self.fusion = SensorFusion(
            self.runtime.post,
            tracker=self.tracker,
            sim_containers=self.aruco,
            mixing=self.mixing,
            signals=sink,
        )
        self.runtime.on_action = self.fusion.on_action
        self.camera_lost_after_s = camera_lost_after_s
        self._last_frame_t = 0.0
        self._injected: list[tuple[float, EventBase]] = []
        self.voice_audio: OfflineVoice | None = None  # enabled by enable_audio_voice()
        self._ticks = 0

    async def __aenter__(self) -> Simulation:
        await self.bus.start()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.bus.stop()

    @property
    def now(self) -> float:
        """Current simulated time."""
        return self.clock.monotonic()

    def inject(self, t: float, event: EventBase) -> None:
        """Post a raw event at time ``t``."""
        self._injected.append((t, event))
        self._injected.sort(key=lambda x: x[0])

    def enable_audio_voice(self, transcribe: Transcriber) -> OfflineVoice:
        """Route mic audio through VAD/STT/intent instead of (or besides) text commands."""
        rt = self.runtime

        def ctx():  # type: ignore[no-untyped-def]
            st = rt.state
            return self.recipe, (st.step if st.status.value == "running" else None)

        self.voice_audio = OfflineVoice(transcribe, ctx)
        return self.voice_audio

    def say(self, t: float, text: str) -> None:
        """Script an utterance."""
        self.voice.add(t, text)

    async def post_now(self, event: EventBase) -> None:
        """Post an event at the current time and process it immediately."""
        self.runtime.post(event)
        await self.runtime.pump()

    async def step_tick(self) -> None:
        """Advance one tick."""
        self._ticks += 1
        t = round(self._ticks * self.tick, 6)
        self.clock.advance_to(t)
        for text in self.voice.due(t):
            self.runtime.post(to_command(text))
        while self._injected and self._injected[0][0] <= t + 1e-9:
            self.runtime.post(self._injected.pop(0)[1])
        if self.voice_audio is not None:
            for ev in await self.voice_audio.tick(t):
                self.runtime.post(ev)
        self.fusion.on_scale_reading(self.scale.sample(t))
        if self.camera.available(t):
            self._last_frame_t = t
            self.fusion.on_camera_status(True, t)
            self.fusion.on_sim_frame(self.camera.frame(t))
        elif t - self._last_frame_t >= self.camera_lost_after_s:
            self.fusion.on_camera_status(False, t)
        self.speech.scheduler.tick(t)
        await self.runtime.pump()

    async def run_until(self, t_end: float, stop_on_end: bool = True) -> None:
        """Advance until ``t_end`` (or until the session ends)."""
        while self.now + self.tick <= t_end + 1e-9:
            await self.step_tick()
            if stop_on_end and self.runtime.ended:
                return
