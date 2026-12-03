"""Input events, as a discriminated union on ``type``.

Every event carries a monotonic timestamp (``ts_mono``, seconds, used by the engine), a wall
timestamp (``ts_wall``, epoch seconds, for humans and logs) and a ``source``.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

EventSource = Literal["voice", "scale", "vision", "timer", "user", "system", "sim", "replay"]


class Intent(StrEnum):
    """Voice command intents, produced by the deterministic intent parser."""

    START = "start"
    REPEAT = "repeat"
    SKIP = "skip"
    BACK = "back"
    PAUSE = "pause"
    RESUME = "resume"
    WAIT = "wait"
    CONTINUE = "continue"
    TIME_LEFT = "time_left"
    DONE = "done"
    CLOSE_ENOUGH = "close_enough"
    REMOVE_SOME = "remove_some"
    OVERRIDE_CONTAINER = "override_container"
    SET_TIMER = "set_timer"
    CANCEL_TIMER = "cancel_timer"
    STOP_SESSION = "stop_session"
    WHATS_NEXT = "whats_next"
    HOW_MUCH = "how_much"
    SAY_DIFFERENTLY = "say_differently"
    SPEAK_SLOWER = "speak_slower"
    SPEAK_FASTER = "speak_faster"
    LOUDER = "louder"
    QUIETER = "quieter"
    CONFIRM_YES = "confirm_yes"
    CONFIRM_NO = "confirm_no"
    #: "What is the plan?": the recipe read-out, any time.
    PLAN = "plan"
    #: "Read it again": the read-out again before cooking (a step repeat while cooking).
    READ_AGAIN = "read_again"
    #: A cooking question (substitutions etc.). Answered via QuestionAnswered; never changes state.
    OTHER_QUESTION = "other_question"
    UNKNOWN = "unknown"


class EventBase(BaseModel):
    """Fields shared by all events."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Safety events must never be dropped by the bus and always produce speech.
    safety: ClassVar[bool] = False

    ts_mono: float = 0.0
    ts_wall: float = 0.0
    source: EventSource = "system"


class VoiceCommand(EventBase):
    """A recognized spoken command. ``slot`` holds e.g. the container name for overrides."""

    type: Literal["voice_command"] = "voice_command"
    intent: Intent
    text: str = ""
    slot: str | None = None
    value: float | None = None
    #: Recognition x intent confidence (1.0 for typed input). Low-confidence destructive
    #: intents (skip, back, stop session) are confirmed before acting.
    confidence: float = Field(default=1.0, ge=0, le=1)


#: Where the evidence for an ingredient came from. ``camera``: its tag was decoded in enough
#: consecutive real frames. ``manual``: the user explicitly confirmed it (button or "this is
#: sugar"). ``simulated``: the simulator showed it (simulated mode only, always labelled).
Evidence = Literal["camera", "manual", "simulated"]


class IngredientCandidateSeen(EventBase):
    """A registered tag started showing up; not yet stable (for the screen and the log only)."""

    type: Literal["ingredient_candidate_seen"] = "ingredient_candidate_seen"
    marker_id: int
    ingredient: str
    frames_seen: int = Field(ge=1)


class IngredientConfirmed(EventBase):
    """The EXPECTED ingredient's container is confirmed. Never inferred from missing data: it
    needs its tag in N consecutive frames (camera or simulator) or an explicit user action."""

    type: Literal["ingredient_confirmed"] = "ingredient_confirmed"
    #: None only for a manual confirmation of an ingredient without a tag.
    marker_id: int | None
    ingredient: str
    frames_seen: int = Field(default=0, ge=0)
    evidence: Evidence


class IngredientLost(EventBase):
    """The confirmed container left the camera's view (logged; no speech)."""

    type: Literal["ingredient_lost"] = "ingredient_lost"
    marker_id: int


class WrongIngredientShown(EventBase):
    """A different registered container was held up steadily while another was expected."""

    type: Literal["wrong_ingredient_shown"] = "wrong_ingredient_shown"
    marker_id: int
    ingredient: str
    expected: str | None = None


class WeightStable(EventBase):
    """Net bowl weight has been stable for the tracker's window."""

    type: Literal["weight_stable"] = "weight_stable"
    grams: float


class PourProgress(EventBase):
    """Periodic progress during a tracked pour (high rate, may be dropped)."""

    type: Literal["pour_progress"] = "pour_progress"
    grams: float
    target_grams: float
    #: Pour rate in g/s (telemetry; the engine does not use it).
    rate_g_s: float | None = None
    #: Seconds until the target at the current rate, if pouring (telemetry).
    eta_s: float | None = None


class TargetReached(EventBase):
    """Poured amount is within tolerance of the target and stable."""

    type: Literal["target_reached"] = "target_reached"
    grams: float
    target_grams: float
    #: The step whose pour produced it (stamped by the fusion hub); another step drops it.
    step_id: str | None = None


class Overshoot(EventBase):
    """Poured amount exceeds target + tolerance."""

    type: Literal["overshoot"] = "overshoot"
    grams: float
    target_grams: float


class BowlLifted(EventBase):
    """The bowl was removed from the scale."""

    type: Literal["bowl_lifted"] = "bowl_lifted"


class BowlReplaced(EventBase):
    """The bowl was put back; ``grams`` is the net poured amount after replacement."""

    type: Literal["bowl_replaced"] = "bowl_replaced"
    grams: float


class ScaleDisconnected(EventBase):
    """The scale stopped reporting."""

    safety: ClassVar[bool] = True
    type: Literal["scale_disconnected"] = "scale_disconnected"


class ScaleReconnected(EventBase):
    """The scale is reporting again."""

    type: Literal["scale_reconnected"] = "scale_reconnected"


class CameraLost(EventBase):
    """No camera frames for a while (unplugged, covered, browser tab closed)."""

    type: Literal["camera_lost"] = "camera_lost"


class CameraRestored(EventBase):
    """Camera frames are arriving again."""

    type: Literal["camera_restored"] = "camera_restored"


class MixingStarted(EventBase):
    """Vision heuristic: mixing motion began."""

    type: Literal["mixing_started"] = "mixing_started"


class MixingPlateau(EventBase):
    """Vision heuristic: the texture-change signal has flattened (``score`` 0..1)."""

    type: Literal["mixing_plateau"] = "mixing_plateau"
    score: float = Field(ge=0, le=1)


class MixingDoneEvent(EventBase):
    """Vision heuristic concluded the batter looks mixed. HEURISTIC, not ground truth."""

    type: Literal["mixing_done"] = "mixing_done"
    confidence: float = Field(default=0.5, ge=0, le=1)
    #: The step whose mixing produced it (stamped by the fusion hub); another step drops it.
    step_id: str | None = None


class MixingInconclusive(EventBase):
    """Vision heuristic cannot judge this mix (``reason``: too_dark, no_contrast, vision_lost).
    The engine gives a time cue instead."""

    type: Literal["mixing_inconclusive"] = "mixing_inconclusive"
    reason: str = "unknown"


class TimerStarted(EventBase):
    """A timer was started by the runtime."""

    type: Literal["timer_started"] = "timer_started"
    timer_id: str
    label: str
    seconds: float


class TimerFired(EventBase):
    """A timer elapsed. Safety event: never dropped."""

    safety: ClassVar[bool] = True
    type: Literal["timer_fired"] = "timer_fired"
    timer_id: str
    label: str = ""
    #: The step the timer was started for (from ``StartTimer.step_id``); None if unknown.
    step_id: str | None = None


class UserDone(EventBase):
    """Explicit non-voice confirmation (button / touch)."""

    type: Literal["user_done"] = "user_done"


class SessionStarted(EventBase):
    """Session begins."""

    type: Literal["session_started"] = "session_started"
    recipe_id: str


class QuestionAnswered(EventBase):
    """A cooking question answered at the edge (LLM). The engine speaks it; no state change."""

    type: Literal["question_answered"] = "question_answered"
    question: str
    answer: str


class SessionEnded(EventBase):
    """Session ends."""

    type: Literal["session_ended"] = "session_ended"
    reason: str = "user"


Event = Annotated[
    VoiceCommand
    | IngredientCandidateSeen
    | IngredientConfirmed
    | IngredientLost
    | WrongIngredientShown
    | WeightStable
    | PourProgress
    | TargetReached
    | Overshoot
    | BowlLifted
    | BowlReplaced
    | ScaleDisconnected
    | ScaleReconnected
    | CameraLost
    | CameraRestored
    | MixingStarted
    | MixingPlateau
    | MixingDoneEvent
    | MixingInconclusive
    | TimerStarted
    | TimerFired
    | UserDone
    | SessionStarted
    | SessionEnded
    | QuestionAnswered,
    Field(discriminator="type"),
]

EVENT_ADAPTER: TypeAdapter[Event] = TypeAdapter(Event)
