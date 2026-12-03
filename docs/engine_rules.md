# Engine rules

The dialogue engine (`backend/app/engine`) is a pure function `step(state, event) -> (state, actions)`.
Time comes only from `event.ts_mono`, stamped at the edges from an injected `Clock`. This document is
the contract the code and tests implement. Each rule names the test that covers it
(`tests/unit/test_engine.py` unless noted).

## 1. Step progression
- A step advances **only** when its effective completion condition is satisfied, or on an explicit
  `skip`. Property test: `test_never_advances_without_completion_or_skip`.
- Completion events: `TargetReached`, `TimerFired` (the step's own timer, once started by the cook), `done` on mixing steps (vision `MixingDone` only suggests),
  `done` / `UserDone`, `close enough`. `continue` / `resume` only *release* a completion that
  already happened while held.
- **One path forward:** `flow.advance` is the only way to leave a step forward. It records the step **by id** in `completed_steps` or `skipped_steps` and logs `step_completed` / `step_skipped`. `back` reopens the step gone back to (`step_uncompleted`), so it counts once more only when it is left forward again. `repeat` re-speaks and changes nothing. Progress is the number of unique ids, never more than the step count (invariant in `validate.py`; `tests/unit/test_step_progress.py`).
- **Step-scoped sensor events:** `TargetReached` and `MixingDoneEvent` carry the `step_id` of the step that armed the sensor (stamped by the fusion hub from the last `ShowStep`). One for another step (queued while the step changed) is ignored and logged `event_wrong_step`; it can never complete the current step.
- `Composite(all|any)` steps arm every leaf at once and advance when the boolean combination holds.

## 2. Effective condition (when the scale is not trusted)
On step entry, a `WeightReached` leaf becomes `VoiceConfirm`, with the reason spoken, when:
1. the target is unknown (no density for the ingredient): *"I don't have a reliable weight for X"*;
2. the target is below `scale_min_reliable_g` (default 5 g): *"2 grams is below what the scale can measure reliably"*;
3. the scale is disconnected: *"the scale isn't connected"*.

The plan is fixed at step entry. A disconnect *mid*-step does not change the condition. The user is
told, and `done` accepts the amount (logged as `user_confirmed_weight`).

## 3. Weight steps
1. Every weighed ingredient: `ExpectContainer`, then wait for **evidence** of identity (`IngredientConfirmed`). Accepted evidence: `camera` (the expected tag decoded in N consecutive frames; real and manual modes), `simulated` (simulated mode only), or `manual` (the confirm button or *"this is X"*), which is allowed only in manual mode, for an ingredient without a tag (*"The X has no tag yet..."*), or after the camera has been lost `manual_after_camera_lost_s` (20 s). A confirmation for another tag, or of a kind the vision mode doesn't allow, is logged `evidence_rejected` and ignored. `done`, `next` and `continue` never confirm an ingredient (*"Show the X container's tag to the camera first."*).
2. Confirmed: *"Got the X. Pour it into the bowl."* (manual: *"Okay, X, confirmed by you. Start pouring."*; logged `ingredient_manual`), then `Tare` and `StartWeightTracking(target, tolerance)`.
3. `PourProgress` crossing each `cue_thresholds` fraction (default 0.8, 0.95) gives one short CUE, once per threshold. A jump past several thresholds gives one cue.
4. `TargetReached` (within tolerance, stable): *"Stop. That's N grams."*, then complete.
5. `Overshoot`: one calm CORRECTION naming the excess and the options (*close enough* / spoon some out). `remove some` keeps tracking until a later `TargetReached` (*"That's right now."*). `close enough`, `continue` or `done` accept the amount and log it.
6. **Never block forever.** `close enough` and `done` always work on a weight step, in any phase.
7. Stale tracker events (wrong `target_grams` for the current step) are ignored.
8. `BowlLifted` mid-pour: CORRECTION to put it back. `BowlReplaced`: CUE with the running total. The tracker at the edge keeps the tare.

## 4. Wrong container
- Speak *"That's {detected}. Please get the {expected}."* (CORRECTION).
- `WrongIngredientShown` (another registered tag held up with the same evidence as a confirmation): *"That looks like X, I need Y."*
- **Cooldown:** at most once per `wrong_container_cooldown_s` (default 10 s), whichever wrong container. Unregistered tags produce no event (an on-screen hint only); hands and other objects produce nothing.
- **"(No,) this is {X}"** is a manual confirmation request: accepted only where manual confirmation is allowed (see 3.1) and X names the expected ingredient; otherwise *"I can only tell the X by its tag..."* or *"...This step needs the Y."*. Every outcome writes an `ingredient_manual` LogNote (claim, expected, allowed, accepted, the last wrong tag).

## 5. Mixing steps (HEURISTIC: the detector only suggests)
- The mixing detector is armed on step entry (when the camera works). It **never completes the step and never starts, pauses or stops a timer.** `MixingStarted` is logged only.
- `MixingDone` from vision: said once, *"This looks mixed. Say done when you're happy."* (CUE), logged as `mixing_detected`; detection stops. The step stays.
- A mixing step completes on **`done`** (or the Done button), at any time, or when its **duration timer** (`min_seconds`, see 6.1) runs out. An explicit `done` wins: the engine never stops you, you stop.
- `MixingInconclusive(reason)` (too dark, no contrast, camera lost) or entering the step without a camera: detection stops, `vision_inconclusive` is logged with the reason. Without a running timer the engine says *"I can't judge the mix from the camera. Say done when it looks smooth."*
- `max_seconds` is passed to the detector (how long it judges) but no longer drives the engine.
- A step's tuned detector parameters (`completion.detector`) travel in `StartMixingDetection.detector`.

## 6. Timers
- Kinds: **recipe** (oven or stovetop, started by a step's `starts_timers`), **step** (the step's own duration, 6.1), **user** (by voice), **internal** (the manual-confirmation offer; never spoken).
- Recipe and user timers are independent of step flow. They survive skip, back and pause.
- Any non-internal `TimerFired` gives a SAFETY Speak, **even mid-pour**. For recipe and user timers it is followed by an INSTRUCTION reminder: *"Back to step N. {last instruction}"* (without *"Say start when you begin."* once the step's timer is going). The pour continues.
- **Timer model** (`engine/state.py` `TimerInfo`): `duration_s` (whole seconds), `state` NOT_STARTED / RUNNING / PAUSED / FINISHED / CANCELLED, `step_id`, `accumulated_s` (running time banked by earlier pauses) and `running_since`. **Remaining = duration − running time**, computed from event timestamps on the injected clock; pauses are excluded and nothing ticks. Finished and cancelled timers move to `past_timers` (last 20) so the review and `/debug/timers` can show them.
- **Accepting `TimerFired`:** only when the timer is RUNNING, has run at least `duration − 0.5 s` (`FIRE_TOLERANCE_S`), and the event's `step_id` (if any) is the timer's own step. Otherwise it is ignored and logged: `timer_fired_early` (re-armed with a `ResumeTimer` for the time really left, so the timer keeps running), `timer_fired_not_running` (paused, not started), `timer_fired_wrong_step`, `timer_unknown` (already finished: a duplicate is never re-applied), `timer_stale` (a step timer firing after its step ended).
- **TimerFired is never lost:** every firing yields a Speak or a LogNote. An unknown timer with a label is still announced. Property tests: `test_timer_fired_is_never_lost`, `test_remaining_stays_in_range_and_never_rises_while_running` (remaining stays in 0..duration, never rises while running, is frozen while paused, and a timer finishes only after its whole duration).
- **Real clock:** a hardware/real session refuses `speed != 1` or `fast_timers` (`CookingSession` raises; `POST /api/sessions` answers 400 "Real sessions run on the real clock"). Simulated sessions run at speed 1 with `fast_timers` off unless asked (`?fast=1`); when either is on, the SIMULATED banner says timers are not real time.
- **`/debug/timers`** (`GET /api/debug/timers`, owner-scoped): each live session's clock, time scale and timers (id, step, duration, running time, remaining, state), refreshed every second.
- Leaving a step cancels its step and internal timers (running or paused), but not recipe or user timers.
- After the last step, if recipe or user timers are still running, the session is `finishing`. It ends when the last one fires.

### 6.1 The step's own timer, by voice (`handlers/step_timer.py`)
- A step **has a duration** if it has a `TimerElapsed` leaf ("rest 5 minutes", "bake 10 minutes"), else a mixing leaf with `min_seconds > 0` ("beat for 90 seconds"; label *Mixing*).
- On entry it waits in **READY**: the instruction ends with *"Say start when you begin."* Nothing runs yet: the cook may still be getting the tray in. The timer exists in state NOT_STARTED (so "time left" can mention it).
- **start / begin / go** (or the Start button): READY → RUNNING, *"Timer started, 3 minutes."* (`StartTimer`). On RUNNING: *"Already running."* On PAUSED: resumes.
- **wait / pause / hold on** (or Pause): RUNNING → PAUSED, *"Okay, waiting until you resume."* (`PauseTimer`; the running time is banked in `TimerInfo.accumulated_s`). Otherwise *"Nothing is running."*
- **resume / continue / keep going** (or Resume): PAUSED → RUNNING, *"Resuming, 1 minute 42 seconds left."* (`ResumeTimer` with the frozen seconds). Otherwise *"Nothing is paused."*
- Time up: `PlaySound(chime)` and *"Time's up."* (SAFETY); the leaf (`timer_elapsed`, or `mixing_done`) is satisfied and the step advances.
- **Ranges** ("bake 9 to 11 minutes, until golden brown"): `TimerElapsed.seconds` is the low end, `max_seconds` the high end, `Step.done_cue` the cue. At the low end: chime and *"It has been 9 minutes. Check if it is golden brown. I will check again in 2 minutes."* (`T.RANGE_CHECK`); the same timer id restarts for the gap. "done" after the check finishes the step; at the high end the normal time-up applies. The importer keeps both ends (`importer/normalize.py` `_duration_range`, `_done_cue`).
- **Background (bake) timer** (`Step.background_timer`; only the cookies bake step has one): the instruction ends *"Put the tray in the oven. Say start when it is in."*; start / wait / resume / time left work as above; it shows in the timer strip next to the oven timer (labelled from the step, "Baking"), started or not. At the end: the same chime as the preheat (recipe timers now emit `PlaySound(chime)` too) and *"The bake time is up. Take the tray out. Say done when it is out."* It **never advances the step by itself**: `done` does (`bake_done_by_user`). With a range, the low-end check comes first. The live screen re-syncs on `visibilitychange` (`{"type": "sync"}` on `/ws/cook`) and shows *"Bake time is up"* if it ended while the tab was hidden.
- Only the current step's timer pauses: the oven and timers you set keep running and still interrupt.
- `time left` works in every state (section 7), e.g. while paused: *"Beating is paused with 2 minutes left."*
- `done` while the step's timer is RUNNING or PAUSED (`step_timer.done_while_timing`): with more than 20 % left, the first `done` asks once, *"There are still 2 minutes left. Say done again to move on, or keep going."*; the next `done` cancels the timer and finishes the step (`step_timer_ended_by_user`). With 20 % or less left it moves on at once. After a range check, `done` finishes the step. `time left` neither answers nor resets the question.
- `done` on a timed non-mixing step whose timer hasn't started: *"The timer hasn't started. Say start when you begin, it's N."* On a mixing step whose timer never started, `done` completes it (the cook judged it by eye).
- Precedence: on a step with an unfinished timer, start/wait/pause/resume/continue act on that timer (unless the session is held or paused for another reason, e.g. the scale was lost). On every other step they keep the meanings in section 7 ("wait" during a pour holds the step).
- Pure: remaining time is `duration − running time` from event timestamps; the runtime only cancels and reschedules deadlines on the injected clock.
- While the assistant is speaking, "how much time is left" is **held and answered when the speech ends** (`AFTER_SPEECH`, `RouteResult.deferred`): it changes nothing, so it is never echo-risky. The self-hearing filter drops it only if it is word for word something the assistant just said.
- While the assistant is speaking, "wait" and "pause" are barge-in intents (`voice/intent_router.py` `BARGE_IN`) and act at once. "start" and "resume" are not: heard over the assistant's own voice (which itself says "Say start...") they are more likely echo, so they are dropped and must be said again once it stops.

## 7. Pause, wait, repeat, back, time left
- `pause` / `wait` (on a step without its own running timer, see 6.1): hold step advancement. Completion events are still recorded; the step advances on `resume` / `continue`. Timers keep running and still interrupt. Pour cues are suppressed while held, but *stop* is still said.
- `repeat`: re-speaks the last INSTRUCTION verbatim. Returns the identical state object. Property test: `test_repeat_does_not_change_state`.
- `back`: returns to the previous step and re-announces it. If that step's ingredient is already in the bowl (pouring had started), the engine says it can't be taken out and offers `continue`. Nothing is re-weighed.
- `time left` (any status, never changes state; `handlers/timers.time_left`, templates in `templates.py`): every non-internal timer, running first (soonest first), then paused, then the step's own timer if not started.
  - one running: *"About 3 minutes left on beating."* (rounded: whole minutes from 2 minutes up)
  - one paused: *"Beating is paused with 3 minutes left."*
  - one not started: *"The beating timer has not started. It is 4 minutes. Say start when you begin."*
  - several: *"Baking has 6 minutes 20 seconds left. Preheating has not started."* (+ *"Say start when you begin."* if the step's timer waits)
  - none: *"There is no timer right now."*
  - Phrasings: the phrase bank, a structured rule (a question word then a time word: "what's the timer at", "how long until it's done", "is it done yet") and known mishearings ("how much times left", "how much time is lift"). Table test: `tests/unit/test_time_left_voice.py` (40 phrasings, every state).
  - Every final transcript is logged with its intent, confidence, and accepted/dropped reason as a `voice_heard` signal line in the session log.

### 7.1 The recipe read-out (`handlers/briefing.py`, status `BRIEFING`)
- On start, `config.readout` decides: `off` goes to step 1 (the engine default, used by tests and scenarios); `on` reads the plan and waits in `BRIEFING`; `ask` says *"Do you want me to read the recipe first? Say yes or no."* (`yes` reads it, `no` goes to step 1). The app's user setting defaults to `on` and a session may override it (`StartIn.readout`).
- The plan is `templates.render_plan(recipe)`, from the recipe data only (no LLM): *"Here is the plan for X: 18 steps, about 45 minutes in all. First, … Then, … After that, … Next, … Finally, …. Say start when you are ready, or say read it again."* Consecutive weighed additions are one phrase (*"add the butter, granulated sugar and brown sugar"*); every other step is one clause, with its timer length when the text has no number. Each step appears at most once. If the estimate (2.5 words/s × the user's speaking rate) is over 75 s, clauses are shortened, then 2–3 are joined per sentence.
- In `BRIEFING`: `start`, `skip`, `done`/Next, `continue` go to step 1 (no step is skipped); `read it again`, `what is the plan` and `repeat` read it again; `time left` answers as usual; anything else changes nothing. "stop"/"wait" interrupts the speech (barge-in); a held "what is the plan" or "read it again" is answered after speech.
- While cooking: `what is the plan` reads the plan without the closing line and is not remembered (so `repeat` still repeats the step); `read it again` repeats the step.

## 8. Race rules
| Situation | Winner | Behavior |
|---|---|---|
| User says **wait** in the same instant the scale reports **target reached** | User | Say stop, hold the step, advance on **continue** |
| **TimerFired** during a pour | Timer (safety) | SAFETY alert, then a reminder; the pour keeps tracking |
| **skip** while a target-reached event is in flight | Skip | Step advances once; the late `TargetReached` has a stale target and is ignored |
| **done** said twice within `voice_debounce_s` (1 s) | First | Duplicate ignored, so a double "done" cannot skip two steps |
| **Overshoot** then **TargetReached** after spooning out | Weight | Accept ("That's right now.") |
| Vision **MixingDone** | The cook | A suggestion only (*"This looks mixed..."*); `done` or the step's timer completes the step |
| Scale **disconnects** mid-pour | User | **Pause the step** (`hold=paused`): *"I've lost the scale, so I've paused this step... say continue and I'll take your word for it."* **continue**/**done** accepts the amount (logged `user_confirmed_weight`). If the scale returns first: *"The scale is back. Say continue to carry on."*, then **continue** resumes weighing. Waiting for a container: *"...say done once the X is in"* (unchanged) |
| **Marker** seen while a pour is being weighed | Pour | Fusion drops it (`fusion: marker_during_pour`); no wrong-container correction. When the next step expects a container, the one still in view is re-announced |
| **Bowl lifted** during mixing | Mixing pauses | Fusion suspends the mixing detector; on replace it restarts its plateau window |
| **Camera lost** while a container is expected | Evidence | Said once: *"The camera isn't sending video, so I can't check the X tag yet. I'll wait."* The engine keeps waiting; **continue**/**done** confirm nothing. After 20 s (an internal timer) it offers manual confirmation (*"Say this is X, or press confirm..."*). Camera back: the offer is cancelled. Entering such a step with the camera out does the same |
| **Camera lost** on a mixing step (or entering one without a camera) | The cook | Same as `MixingInconclusive` with reason `vision_lost`; the timer and `done` still work |
| Events after the session ended | None | Ignored, except a late `TimerFired`, which is logged |

### Sensor fusion (`app/fusion/`)
All sensor input reaches the engine through `SensorFusion`, in simulation and on real hardware
alike. It owns the race rules above that are about sensors, emits `CameraLost`/`CameraRestored`
once per outage (2 s without frames), and writes v3 `signal` lines to the session log:

| Signal | Rate |
|---|---|
| `scale_raw` | every reading (full precision) |
| `scale_filtered` | 5 Hz |
| `scale_status`, `camera` | on change |
| `marker_frame` | every processed frame while a container is expected |
| `markers` | on change, plus 1 Hz while any are visible |
| `mixing` | 2 Hz while armed |
| `fusion` | each time a rule fires |

`python -m app.storage.replay --signals log.jsonl` re-runs the tracker and recognizer on
`scale_raw` and `marker_frame` and checks that they re-derive the weight and container events the
engine consumed (all simulator scenarios do). Mixing signals are for inspection; frames are never
logged.

## 9. Speech priorities and preemption
`SAFETY (50) > CORRECTION (40) > INSTRUCTION (30) > CUE (20) > CHATTER (10)`

The engine only labels speech. The speech output at the edge enforces these rules:
1. A higher-priority utterance **preempts** a lower one that is playing, which is cut off.
2. Equal priority **queues** in order (instruction after instruction).
3. A queued **CUE** is dropped if a newer CUE, a CORRECTION or a SAFETY alert arrives before it plays (stale "almost there"). An INSTRUCTION arriving behind it does not drop it.
4. **CHATTER** is dropped rather than queued behind anything else.
5. SAFETY is never dropped. Two SAFETY alerts queue.
6. After a preempted INSTRUCTION, the engine's reminder (or the user's *repeat*) restores context. The edge does not replay cut-off speech.

## 10. Voice: information, confirmation, questions (V4)
- **Information intents never change state** (property-tested): `repeat`, `say it differently`, `what's next`, `how much` (current or named ingredient, plus progress during a pour), cooking questions, and speech adjustments (`slower`, `faster`, `louder`, `quieter`; these emit `AdjustSpeech` for the speech queue). They aren't debounced.
- **Confirmation of risky commands:**
  - `skip`, `back` and `stop session` with `VoiceCommand.confidence` below `confirm_below` (0.75) don't act. The engine asks "Did you want to skip this step? Say yes or no." (CORRECTION) and stores `pending_confirm` for `confirm_window_s` (8 s).
  - `yes` executes the stored command; `no` says "Okay, carrying on."
  - Any other state-changing command cancels the question; information intents don't.
  - A `yes` after the window, or with nothing pending, is answered with "Okay." and does nothing.
  - The confidence is min(STT confidence, intent confidence). LLM-classified intents always carry 0.7, so a skip the model inferred is always confirmed.
- **Cooking questions:** a `QuestionAnswered(question, answer)` event (answer produced at the edge by the optional LLM) is spoken at CUE priority, logged as `question_answered`, and changes nothing. In particular it doesn't become the "last instruction" that repeat replays. Without an LLM, `other_question` gets "I can't answer cooking questions yet."
- **Edge rules** (`app/voice/intent_router.py`, before the engine):
  - The self-hearing filter drops transcripts matching recent assistant speech.
  - While the assistant is speaking, only `stop`/`wait`, `pause` and `repeat` are acted on.

## 11. Determinism
Same initial state plus the same event sequence gives byte-identical actions (`test_deterministic`).
The engine imports no I/O, time or randomness modules. This is enforced by import-linter and `tests/unit/test_engine_purity.py`.
