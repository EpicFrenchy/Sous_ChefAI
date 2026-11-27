# PROGRESS

## Done
- M1 Scaffolding and tooling: uv project, Makefile, CI, pre-commit, import-linter purity contract, CLAUDE.md, placeholder test.
- M2 Domain models: Recipe, Ingredient, Step, CompletionCondition union (incl. recursive Composite), Event union (19 types, adds ScaleReconnected), Action union, SpeechPriority, JSON schemas in docs/schemas/ with staleness test.

- M3 Units and densities: quantity parser (fractions, mixed, unicode, ranges), unit normalization/conversion, cited density table (40 entries, salt split by type/brand, ambiguous aliases), `grams_for` with confidence; `WeightReached.target_grams` is now optional (None = use ingredient grams).

- M4 Event bus: `Clock` protocol with `RealClock` and deterministic `FakeClock` (ordered `call_later`, `advance_to`, fake `sleep`); `EventBus` with per-subscriber bounded queues, error isolation, NEVER_DROP backpressure for safety/state events and DROP_OLDEST for telemetry.

- M5 Dialogue state machine: pure `step(state, event)` (time from `event.ts_mono`), step plans with VoiceConfirm fallback (unknown density / <5 g / no scale), container cooldown and override, pour cues/stop/overshoot/close-enough, mixing min/max via internal timers, parallel timers with SAFETY interrupt and reminder, pause/wait/continue, back with can't-un-pour handling, voice debounce, finishing-while-timers-run. 55 behavior tests plus 5 hypothesis properties (validity, no advance without completion/skip, TimerFired never lost, repeat identity, determinism). Rules in docs/engine_rules.md.

- M6 Simulators and scenario DSL: Scale/Camera/Voice/Speech interfaces; SimulatedScale (pours, noise, drift, bumps, lift/replace, disconnect, saturation spikes), WeightTracker (median filter, stability, overshoot hold, lift/disconnect detection), ArUco detector with debounce + registry, HeuristicMixingDetector (motion + texture plateau), deterministic intent parser with optional fallback hook, SpeechScheduler implementing the preemption rules, SessionRuntime (edge executor), Simulation harness, YAML DSL + runner (`make scenarios`). 14 scenarios, all passing, also run under pytest. Intent-parser bug found by a scenario ("that's close enough" parsed as a container override) and fixed.

- M7 Session log and replay: JSONL `SessionLogWriter` (self-contained header with recipe + config, schema_version 1, sorted keys, byte-deterministic), strict `parse_log`, `replay()` through a fresh pure engine on a FakeClock with first-divergence reporting, `python -m app.storage.replay`. Golden logs in data/golden/ (`make golden`) with two tests each: replays identically, and the scenario still produces the same log.

- M8 Recipes: data/recipes/chocolate_chip_cookies.json (18 steps) and pancakes.json (16 steps), grams computed from the density table at load time, `_notes` on uncertain values, validator CLI (`make validate-recipes`), end-to-end scenarios 15 and 16 plus golden logs. A scenario showed the tracker calling a 6 g target at 5.1 g mid-trickle; the stability band now shrinks with tight tolerances (now 5.8 to 5.9 g).

## In progress
- M9 Terminal dev console

## Next
- Final docs pass (architecture.md), acceptance check

## Open questions
- The density source (King Arthur Baking ingredient weight chart) cannot be reached from this cloud session (network allowlist). A personal `Sous_ChefAI` cloud environment allowing that host was created, but the fetch tool still could not resolve it and a direct download was blocked by the session's permission policy. So 39 of 40 values are from memory and flagged `needs_verification`; see docs/density_todo.md. Only water is derived (not recalled).
- Recipe quantities are from memory of the classic Toll House recipe and a common pancake ratio; see docs/recipe_todo.md.
