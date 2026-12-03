# Bugfix report 7: the Chocolate Chip Cookies run

Five problems were observed in a full run. This report gives the evidence for each one, where its cause lives, and the test written first to catch it.

## The session log

The log of the real run was not available. It is written on the machine that ran the server (`data/session_logs/<user>/<session>.jsonl`). This container holds only older pancake test runs from November.

So the run is reproduced by `scripts/make_bugfix7_fixture.py`, which writes `backend/tests/fixtures/sessions/cookies_symptoms.jsonl`. The script drives a real `CookingSession` the way the setup screen starts a simulated session:

- `vision=simulated`;
- the simulated cook's autopilot;
- `fast_timers: true`, as `Setup.tsx` sends it.

It runs all 18 steps. It also asks "how much time is left" on the creaming step and says "last step" on step 18.

The fixture contains engine events and actions only. The raw sensor signal lines (2 MB) are stripped. It replays identically:

```
$ uv run python -m app.storage.replay tests/fixtures/sessions/cookies_symptoms.jsonl
OK: 144 events, 159 actions replayed identically
```

**Found on the way:** simulated sessions could not be replayed at all.

- `CookingSession` wrote the log header with `vision_mode: real`, but `Simulation` runs the engine with `vision_mode: simulated`.
- So the first container confirmation diverged on replay (`evidence_rejected`).
- Fixed in M0, because the reproduction needs it: the session now logs the configuration the engine really uses.

Timeline from the fixture (time in seconds on the session clock):

```
  26.4 voice  time_left  "how much time is left"  say: "Oven preheat: 9 minutes 34 seconds left."
  28.9 voice  start                                say: "Timer started, 1 minute 30 seconds."
 217.4 voice  done   show: bake   say: "Into the oven. I'll time 10 minutes. ..."
 220.0 voice  start                                say: "Timer started, 10 minutes."
 600.0 timer  oven_preheat                         say: "Oven preheat timer is done!"
 820.0 timer  step:bake   show: cool               say: "Time's up." ...
 822.6 voice  start                                say: "Timer started, 2 minutes."
 942.6 timer  step:cool   show: rack
 942.7 voice  back "last step"  show: cool         <- step 17 entered again
 945.2 voice  start (autopilot)
1065.2 timer  step:cool   show: rack               <- step 18 entered again
1067.8 voice  done                                 say: "That's the last step. Enjoy ..."
```

## The hypotheses

| | Hypothesis | Verdict | Evidence |
|---|---|---|---|
| a | Unit mix-up, or a range parsed wrongly | **No unit mix-up. The range is lost.** | `StartTimer(seconds=600)` → `TimerFired` 600.0 s later on the session clock (220.0 → 820.0). The recipe stores "9 to 11 minutes" as a single 600 s (the midpoint). The importer keeps the low end and drops the high end (`importer/normalize.py _duration_s`). The screen can't show "9 to 11". |
| b | A sped-up or simulated clock in effect | **Confirmed: this is problem 3.** | `CookingSession._run_sim` runs ticks with no sleep whenever `fast_timers` is on and "only a timer is waiting" (`cooking/session.py`, `_only_timer_waiting`). `Setup.tsx` sends `fast_timers: mode === "simulated"`, the API default is `fast_timers: True`, and nothing on screen says so. The 600 sim-seconds of baking passed in about 2 wall seconds. Test: `test_a_ten_minute_timer_takes_ten_minutes_with_the_default_session_settings`: with the default settings, the whole 10-minute step had already finished 2 wall seconds after "start". |
| c | Pause/resume arithmetic | **Ruled out.** | No pause in this run. The M4 tests (`tests/unit/test_step_timers.py`) check that the frozen remaining time survives a 10-minute pause on the fake clock. M1 adds a property test over random start/wait/resume sequences. |
| d | A duplicated or late `TimerFired` re-entering a step | **Ruled out.** | `test_a_late_timer_fired_does_not_reenter_a_step`: a second `TimerFired` for the previous step's timer is ignored (it is no longer in `state.timers`). In the fixture, step 17 is re-entered by a **BACK** command at 942.7 ("last step" is a BACK phrase in `voice/intents.py`). The simulated cook then says "start", and the fast-forward runs the 2-minute timer at once. |
| e | Progress counts events, not unique steps | **Confirmed: this is problem 1.** | `notes/metrics.py compute_metrics`: `"steps_completed": len(shows)`, where `shows` is every `ShowStep` action. 18 + cool again + rack again = 20. Test: `test_progress_never_exceeds_the_total` (20 ≤ 18 fails). |
| f | The review shows planned time as actual | **Ruled out as stated; misleading in practice.** | "Actual" is measured (`ShowStep` → next `ShowStep`), but on the **simulated clock**, which was fast-forwarded (b). So a 600 s timer measures 602.6 s. For timed steps it also adds the time before "start" to the running time. The review has one row per *visit* (`metrics["steps"]`), so step 17 is listed twice. Test: `test_review_lists_each_step_once`. |
| g | "Time left" only registered in some states, or filtered away | **Confirmed, three causes.** | See problem 4. |

## Problem by problem

### 1. "finishing 20 of 18 steps"
- **Cause:** `app/notes/metrics.py` `compute_metrics` counts `ShowStep` actions. Every entry is counted: re-entering a step after "back", and review-only visits.
- **Log lines:** `show_step cool` at 820.0 and at 942.7; `show_step rack` at 942.6 and at 1065.2.
- **Test:** `tests/regression/test_bugfix7.py::test_progress_never_exceeds_the_total`.
- **Fixed in:** M2.

### 2. Step 17 listed twice, and timed steps with actual exactly equal to the plan
- **Cause, the repeated row:** step 17 really was entered twice, by a BACK command (`engine/handlers/voice.py go_back`). In the real run, the BACK came from something the user said or something misheard: "last step", "previous" and "back up" are BACK phrases. The review then lists one row per visit (`metrics.py`).
- **Cause, actual = planned:** the simulated clock was fast-forwarded (b), so the measured time is exactly the timer length.
- **Not the cause:** a late or duplicate `TimerFired` (d). Tested.
- **Tests:** `test_review_lists_each_step_once`, `test_a_late_timer_fired_does_not_reenter_a_step`.
- **Fixed in:** M2 (one row per step, with visits; timer running time shown apart from time on the step) and M1 (no hidden fast-forward).

### 3. The bake timer finished after about 2 seconds
- **Cause:** `fast_timers` (b).
  - `cooking/session.py` `_run_sim` skips the real-time sleep while only a timer is waiting.
  - `api/routes/sessions.py` `StartIn.fast_timers = True`.
  - `frontend/src/app/pages/record/Setup.tsx` sends `fast_timers: mode === "simulated"`.
  - The SIMULATED banner mentions the camera and scale, not time.
- **Also:** the end of the bake timer advances the step by itself ("Time's up.", then step 17 at 820.0).
- **Test:** `test_a_ten_minute_timer_takes_ten_minutes_with_the_default_session_settings`.
- **Range:** "9 to 11 minutes" became 600 s. Test: `test_bake_range_keeps_both_ends`.
- **Fixed in:** M1 (ranges, no hidden fast-forward) and M4 (the bake timer never advances by itself).

### 4. "How much time is left?" while mixing was never understood
Three causes, each tested:

1. **The router drops it while the assistant speaks.**
   - `voice/intent_router.py` accepts only wait/pause/repeat during speech (`BARGE_IN`). Anything else is dropped with reason `assistant_speaking`.
   - Mixing steps talk a lot: the instruction, the "say start" prompt, the oven reminders. So a question asked during or just over that speech is lost.
   - Test: `test_time_left_while_the_assistant_speaks_is_answered`.
2. **The answer leaves out the step's own timer before "start".**
   - `engine/handlers/timers.py time_left` lists only running timers.
   - On the creaming step (fixture, 26.4 s) the answer was "Oven preheat: 9 minutes 34 seconds left." The mixing timer wasn't mentioned at all. Without the oven it would be "There are no timers running."
   - Test: `test_time_left_mentions_a_step_timer_that_has_not_started`.
3. **"Done" answers with the time left.**
   - On a timed step, `step_timer.not_done_reply` answers "There's still 2 minutes 50 seconds on this step's timer. Say skip to move on anyway."
   - This is the "when I said done, it told me the time left" you saw.
   - Test: `test_done_with_most_of_the_timer_left_asks_once`.

Not causes:
- The text parser understands most phrasings, including "how much times left" and "how much time is lift".
- The self-hearing (echo) filter only drops the question if the assistant itself said it.
- One wrong parse remains: "what's the timer at" → *what's next*. Fixed in M3.

The raw transcript of a dropped utterance is not in the session log, which is why misses were hard to find. Fixed in M3 (`voice_heard` lines).

**Fixed in:** M3.

### 5. No way to see the recipe before starting
- **Cause:** `frontend/src/app/pages/record/Overview.tsx` shows the ingredients and a step *count*, never the steps, although `GET /api/recipes/{id}` returns them.
- **Test:** `frontend/src/app/pages/record/record.test.tsx`, "lists every step before cooking" (`it.fails`).
- **Fixed in:** M5 (all steps on the overview) and M6 (preview and read-out).

## Tests written first

`backend/tests/regression/test_bugfix7.py`. Each test is `xfail(strict=True)` until its fix removes the marker:

| Test | Problem | Fixed in |
|---|---|---|
| `test_fixture_replays_identically` (passes) | the reproduction itself | |
| `test_progress_never_exceeds_the_total` | 1 | M2 |
| `test_review_lists_each_step_once` | 2 | M2 |
| `test_a_late_timer_fired_does_not_reenter_a_step` (passes, rules out d) | 2 | |
| `test_a_ten_minute_timer_takes_ten_minutes_with_the_default_session_settings` | 3 | M1 |
| `test_bake_range_keeps_both_ends` | 3 (a) | M1 |
| `test_time_left_while_the_assistant_speaks_is_answered` | 4 | M3 |
| `test_time_left_mentions_a_step_timer_that_has_not_started` | 4 | M3 |
| `test_done_with_most_of_the_timer_left_asks_once` | 4 | M3 |
| Vitest "lists every step before cooking" (`it.fails`) | 5 | M5 |
