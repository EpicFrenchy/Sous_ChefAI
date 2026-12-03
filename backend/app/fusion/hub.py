"""``SensorFusion``: the one place raw sensor signals become engine events.

Inputs: scale readings (``on_scale_reading``), feature-level simulator frames (``on_sim_frame``),
real camera frame results (``on_frame_result``), camera status (``on_camera_status``) and the
engine's own actions (``on_action``, hooked into the runtime). Outputs: events posted to the
runtime, and signal lines for the session log (``app/fusion/signals.py``).

Race rules (``docs/engine_rules.md`` § Sensor fusion; each is tested):

1. **Target reached vs. "wait"**: weight events are always forwarded; the engine says *"Stop,
   that's enough. I'll wait until you say continue."* while held.
2. **Marker seen during a pour**: container events while a pour is being weighed are dropped
   here and logged (``fusion: marker_during_pour``). Holding up the next container early never
   interrupts the pour; when the engine then expects a container, the one still in view is
   re-announced (``fusion: container_already_presented``).
3. **Bowl lifted during mixing**: the mixing detector is suspended until the bowl is back on
   the scale, then restarts its plateau window (the view jumped).
4. **Camera lost mid-step**: ``CameraLost`` once per outage, ``CameraRestored`` when frames
   return. The engine falls back to voice for containers and to a time cue for mixing.
5. **Scale disconnected mid-pour**: the tracker emits ``ScaleDisconnected`` after its timeout;
   the engine pauses the step and asks the user to continue by voice.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from app.domain.actions import (
    Action,
    ExpectContainer,
    ShowStep,
    StartMixingDetection,
    StartWeightTracking,
    StopMixingDetection,
    StopWeightTracking,
)
from app.domain.events import (
    BowlLifted,
    BowlReplaced,
    CameraLost,
    CameraRestored,
    EventBase,
    IngredientCandidateSeen,
    IngredientConfirmed,
    IngredientLost,
    MixingDoneEvent,
    ScaleDisconnected,
    ScaleReconnected,
    TargetReached,
    WrongIngredientShown,
)
from app.fusion.signals import SignalLogger, SignalSink
from app.sensors.base import ScaleReading
from app.sensors.weight_tracker import WeightTracker
from app.vision.aruco import ArucoContainerDetector
from app.vision.base import Frame
from app.vision.markers import ContainerRecognizer
from app.vision.mixing import CameraMixingDetector, HeuristicMixingDetector
from app.vision.pipeline import AdaptiveRate, FrameResult

Post = Callable[[EventBase], None]
Mixer = HeuristicMixingDetector | CameraMixingDetector


#: Container events that a pour in progress ignores (race rule 2).
MARKER_EVENTS = (IngredientCandidateSeen, IngredientConfirmed, IngredientLost, WrongIngredientShown)


class SensorFusion:
    """Routes sensor signals to the engine and applies the race rules."""

    def __init__(
        self,
        post: Post,
        *,
        tracker: WeightTracker,
        recognizer: ContainerRecognizer | None = None,
        sim_containers: ArucoContainerDetector | None = None,
        mixing: Mixer | None = None,
        rate: AdaptiveRate | None = None,
        signals: SignalSink | Callable[[float, str, dict[str, Any]], None] | None = None,
    ) -> None:
        self._forward = post
        #: The step the engine last showed: the step that armed the scale / mixing detector.
        self.step_id: str | None = None
        self.tracker = tracker
        self.recognizer = recognizer or (sim_containers.recognizer if sim_containers else None)
        self.sim_containers = sim_containers
        self.mixing = mixing
        self.rate = rate
        self.signals = SignalLogger(signals)
        self.pouring = False
        self.expecting_container = False
        self.camera_ok = True
        self.dropped: list[tuple[float, str]] = []

    # --- engine actions -----------------------------------------------------------------
    def _post(self, ev: EventBase) -> None:
        """Forward to the engine, stamping completion events with the step that armed them."""
        if isinstance(ev, TargetReached | MixingDoneEvent) and ev.step_id is None:
            ev = ev.model_copy(update={"step_id": self.step_id})
        self._forward(ev)

    def on_action(self, t: float, a: Action) -> None:
        """Observe the engine's actions (runtime ``on_action`` hook)."""
        if isinstance(a, ShowStep):
            self.step_id = a.step_id
        if isinstance(a, ExpectContainer):
            self.expecting_container = True
            rec = self.recognizer
            if rec is not None:
                # The recognizer decides expected vs wrong. A container already held steadily
                # (e.g. through the end of the previous pour) is evaluated now.
                early = rec.expect(a.tag_id, a.ingredient_name, t)
                if early and self.camera_ok:
                    self._rule(t, "container_already_presented", tag_id=rec.presented)
                    for ev in early:
                        self._post(ev)
        elif isinstance(a, StartWeightTracking):
            self.pouring = True
            self.expecting_container = False
            if self.recognizer is not None:
                self.recognizer.expect(None, None)
        elif isinstance(a, StopWeightTracking):
            self.pouring = False
        elif isinstance(a, StartMixingDetection | StopMixingDetection | ShowStep):
            self.expecting_container = False
            if self.recognizer is not None:
                self.recognizer.expect(None, None)  # a new step re-arms it if it needs one
        if self.rate is not None:
            mixing_armed = self.mixing is not None and self.mixing.armed
            self.rate.demand = (
                self.expecting_container or mixing_armed or isinstance(a, StartMixingDetection)
            )

    def _rule(self, t: float, rule: str, **data: Any) -> None:
        self.dropped.append((t, rule))
        self.signals.log(t, "fusion", {"rule": rule, **data})

    def post(self, t: float, ev: EventBase) -> None:
        """Forward an event to the engine unless a race rule drops it."""
        if isinstance(ev, MARKER_EVENTS) and self.pouring:
            self._rule(
                t,
                "marker_during_pour",
                marker_id=getattr(ev, "marker_id", None),
                event=type(ev).__name__,
            )
            return
        if isinstance(ev, BowlLifted) and self.mixing is not None and self.mixing.armed:
            self.mixing.suspend()
            self._rule(t, "bowl_lifted_mixing_suspended")
        elif isinstance(ev, BowlReplaced) and self.mixing is not None and self.mixing.suspended:
            self.mixing.resume()
            self._rule(t, "bowl_replaced_mixing_resumed")
        self._post(ev)

    # --- scale --------------------------------------------------------------------------
    def on_scale_reading(self, r: ScaleReading) -> None:
        """One scale reading (simulated or real)."""
        sig = self.signals
        if sig.enabled:
            g = r.grams  # full precision: re-derivation must see exactly what the tracker saw
            sig.log(r.t, "scale_raw", {"g": g, "raw": r.raw, "sat": r.saturated, "fault": r.fault})
        events = self.tracker.update(r)
        tr = self.tracker
        if sig.enabled:
            for ev in events:
                if isinstance(ev, ScaleDisconnected | ScaleReconnected):
                    sig.log(r.t, "scale_status", {"connected": isinstance(ev, ScaleReconnected)})
            if tr.filtered is not None:
                sig.log(
                    r.t,
                    "scale_filtered",
                    {
                        "filtered": round(tr.filtered, 2),
                        "net": None if tr.net is None else round(tr.net, 2),
                        "stable": tr.stable,
                        "rate": round(tr.pour.rate, 2),
                        "eta": tr.pour.eta,
                        "target": tr.target,
                        "lifted": tr.lifted,
                    },
                )
        for ev in events:
            self.post(r.t, ev)

    # --- vision -------------------------------------------------------------------------
    def _log_markers(self, t: float) -> None:
        rec = self.recognizer
        if rec is None or not self.signals.enabled:
            return
        primary = rec.primary(rec.last_detections) if rec.last_detections else None
        if self.expecting_container:
            self.signals.log(t, "marker_frame", {"primary": primary})
        ids = tuple(sorted(d.id for d in rec.last_detections))
        if ids or self.signals._last_key.get("markers") not in (None, ()):
            self.signals.log(
                t,
                "markers",
                {
                    "ids": list(ids),
                    "sizes": [round(d.area**0.5) for d in rec.last_detections],
                    "presented": rec.presented,
                },
                change_key=ids,
            )

    def on_sim_frame(self, frame: Frame) -> None:
        """A simulator frame: containers and mixing through the same rules."""
        if not self.camera_ok:
            return
        events: list[EventBase] = []
        if self.sim_containers is not None:
            events += self.sim_containers.process(frame)
            self._log_markers(frame.t)
        if isinstance(self.mixing, HeuristicMixingDetector):
            events += self.mixing.process(frame)
            if self.mixing.armed:
                self.signals.log(
                    frame.t,
                    "mixing",
                    {
                        "flow": round(frame.motion, 3),
                        "uniformity": round(frame.texture_change, 4),
                        **self.mixing.core.state(),
                    },
                )
        for ev in events:
            self.post(frame.t, ev)

    def on_frame_result(self, res: FrameResult) -> None:
        """A processed real camera frame (``VisionPipeline`` ``on_result``)."""
        t = res.frame.t
        self._log_markers(t)
        if isinstance(self.mixing, CameraMixingDetector) and self.mixing.armed and self.mixing.last:
            self.signals.log(
                t, "mixing", {**self.mixing.last.as_dict(), **self.mixing.core.state()}
            )
        for ev in res.events:
            self.post(t, ev)

    def vision_post(self, ev: EventBase) -> None:
        """For pipelines that post events directly: route through the rules (no frame time)."""
        self.post(ev.ts_mono, ev)

    def on_camera_status(self, ok: bool, t: float = 0.0) -> None:
        """Camera lost or restored (``VisionPipeline`` ``on_status``)."""
        if ok == self.camera_ok:
            return
        self.camera_ok = ok
        self.signals.on_change(t, "camera", {"ok": ok}, ok)
        self._post(CameraRestored(source="vision") if ok else CameraLost(source="vision"))
