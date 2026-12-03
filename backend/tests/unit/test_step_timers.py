"""Voice-controlled step timers on the injected fake clock: the engine and the real runtime.

"Beat for 3 minutes": READY → "start" → RUNNING → "wait" → PAUSED → "resume" → RUNNING → the
chime and "Time's up." Remaining time is frozen while paused, whatever the wall clock does.
Parallel timers (the oven) keep running. Duplicate and invalid commands get short replies.
"""

from __future__ import annotations

from app.domain.actions import PauseTimer, PlaySound, ResumeTimer, Speak, StartTimer
from app.domain.events import Intent, SessionStarted, TimerFired, VoiceCommand
from app.domain.recipe import Recipe
from app.engine.state import TimerPhase, TimerState
from app.events.bus import EventBus
from app.events.clock import FakeClock
from app.recipes.loader import find_recipe, load_recipe
from app.runtime import SessionRuntime
from app.voice.intents import to_command
from tests.engine_helpers import Driver, of_type, said


def beat_recipe(seconds: float = 180, oven_s: float = 300) -> Recipe:
    """test_mini with the rest step turned into "Beat for 3 minutes"."""
    d = load_recipe(find_recipe("test_mini")).model_dump(mode="json")
    for s in d["steps"]:
        if s["id"] == "rest":
            s["instruction_text"] = "Beat the batter for 3 minutes."
            s["completion"] = {"kind": "timer_elapsed", "seconds": seconds, "label": "Beating"}
        if s.get("starts_timers"):
            s["starts_timers"][0]["seconds"] = oven_s
    return Recipe.model_validate(d)


def at_beat(d: Driver) -> None:
    while d.state.step.id != "rest":
        d.at(d.t + 1).voice(Intent.SKIP)


def test_ready_start_wait_resume_and_times_up() -> None:
    d = Driver(recipe=beat_recipe())
    d.start()
    at_beat(d)
    assert said(d.last)[-1].endswith(". Say start when you begin.")
    st = d.state.timer("step:rest")
    assert d.state.timer_phase is TimerPhase.READY
    assert st is not None and st.state is TimerState.NOT_STARTED and st.duration_s == 180
    t0 = d.t + 5
    acts = d.at(t0).voice(Intent.START)
    assert said(acts) == ["Timer started, 3 minutes."]
    assert of_type(acts, StartTimer)[0].seconds == 180
    acts = d.at(t0 + 60).voice(Intent.WAIT)
    assert said(acts) == ["Okay, waiting until you resume."]
    assert of_type(acts, PauseTimer)[0].timer_id == "step:rest"
    # Ten minutes later, still 2 minutes left; "how much time is left" works while paused.
    acts = d.at(t0 + 660).voice(Intent.TIME_LEFT)
    assert "Beating is paused with 2 minutes left." in said(acts)[0]
    acts = d.at(t0 + 661).voice(Intent.RESUME)
    assert said(acts) == ["Resuming, 2 minutes left."]
    rt = of_type(acts, ResumeTimer)[0]
    assert rt.seconds == 120 and rt.timer_id == "step:rest"
    acts = d.at(t0 + 661 + 120).send(TimerFired(timer_id="step:rest", label="Beating"))
    assert of_type(acts, PlaySound)[0].sound == "chime"
    assert said(acts)[0] == "Time's up."
    assert d.state.step.id == "serve"


def test_duplicate_and_invalid_commands() -> None:
    d = Driver(recipe=beat_recipe())
    d.start()
    at_beat(d)
    t = d.t
    assert said(d.at(t + 1).voice(Intent.WAIT)) == ["Nothing is running."]
    assert said(d.at(t + 2).voice(Intent.RESUME)) == ["Nothing is paused."]
    d.at(t + 3).voice(Intent.START)
    assert said(d.at(t + 5).voice(Intent.START)) == ["Already running."]
    assert said(d.at(t + 6).voice(Intent.CONTINUE)) == ["Nothing is paused."]
    d.at(t + 7).voice(Intent.PAUSE)
    assert said(d.at(t + 9).voice(Intent.WAIT)) == ["Nothing is running."]
    # "start" on a paused timer resumes it.
    assert said(d.at(t + 10).voice(Intent.START)) == ["Resuming, 2 minutes 56 seconds left."]
    assert d.state.timer_phase is TimerPhase.RUNNING


def test_a_late_deadline_of_a_paused_timer_is_ignored() -> None:
    d = Driver(recipe=beat_recipe(seconds=30))
    d.start()
    at_beat(d)
    d.at(d.t + 1).voice(Intent.START)
    d.at(d.t + 10).voice(Intent.WAIT)
    d.at(d.t + 30).send(TimerFired(timer_id="step:rest"))
    assert d.state.step.id == "rest" and d.state.timer_phase is TimerPhase.PAUSED


def test_wait_keeps_its_old_meaning_off_timer_steps() -> None:
    d = Driver(recipe=beat_recipe())
    d.start()  # flour: a pour, not a timer step
    acts = d.at(d.t + 1).voice(Intent.WAIT)
    assert "I'll wait" in said(acts)[0] and d.state.hold == "held"


async def test_runtime_pauses_only_the_step_timer_on_the_fake_clock() -> None:
    recipe = beat_recipe(seconds=180, oven_s=300)
    clock = FakeClock()
    bus = EventBus(clock)
    rt = SessionRuntime(recipe, clock, bus)
    await bus.start()

    async def say(text: str) -> None:
        rt.post(to_command(text))
        await rt.pump()

    rt.post(SessionStarted(recipe_id=recipe.id))
    await rt.pump()
    while rt.state.step.id != "rest":
        clock.advance(2)  # past the voice debounce
        await rt.pump()
        await say("skip")
    assert rt.running_timer_ids() == ["oven"]
    await say("go")
    assert rt.running_timer_ids() == ["oven", "step:rest"]
    clock.advance(60)
    await rt.pump()
    await say("hold on")
    assert rt.running_timer_ids() == ["oven"]  # the oven keeps running
    clock.advance(600)  # ten minutes: the oven fires, the paused step timer does not
    await rt.pump()
    texts = [i.action.text for i in rt.trace if isinstance(i.action, Speak)]
    assert "Oven timer is done!" in texts and "Time's up." not in texts
    assert rt.state.step.id == "rest"
    await say("keep going")
    assert "Resuming, 2 minutes left." in [
        i.action.text for i in rt.trace if isinstance(i.action, Speak)
    ]
    clock.advance(119)
    await rt.pump()
    assert rt.state.step.id == "rest"
    clock.advance(1)
    await rt.pump()
    texts = [i.action.text for i in rt.trace if isinstance(i.action, Speak)]
    assert "Time's up." in texts
    assert rt.state.step.id == "serve"
    await bus.stop()


def test_button_commands_are_the_same_commands() -> None:
    """The on-screen Start / Pause / Resume buttons post these texts."""
    assert [to_command(t).intent for t in ("start", "wait", "resume")] == [
        Intent.START,
        Intent.WAIT,
        Intent.RESUME,
    ]
    assert isinstance(to_command("start"), VoiceCommand)


async def test_wait_is_heard_while_the_assistant_speaks_start_is_not() -> None:
    from app.voice.intent_router import IntentRouter

    router = IntentRouter()
    res = await router.route("wait a second", 1.0, 10.0, assistant_speaking=True)
    assert res.accepted and res.events[0].intent is Intent.WAIT  # type: ignore[attr-defined]
    res = await router.route("start", 1.0, 20.0, assistant_speaking=True)
    assert not res.accepted  # likely echo of "Say start when you begin."
