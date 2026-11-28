# PROGRESS

## Done
- **M1 Scaffolding**: uv project (Python 3.11), Makefile, GitHub Actions CI, pre-commit, import-linter engine-purity contract, CLAUDE.md.
- **M2 Domain models**: Recipe, Ingredient, Step, CompletionCondition union (recursive Composite), 19 events (adds `ScaleReconnected`), 12 actions, `SpeechPriority`. JSON schemas in `docs/schemas/` with a staleness test. `WeightReached.target_grams` is optional (None means "use the ingredient's computed grams").
- **M3 Units and densities**: quantity parser (fractions, mixed numbers, unicode, ranges), unit conversion, 40-entry cited density table (salt split by type and brand, ambiguous aliases), `grams_for` with a confidence level.
- **M4 Event bus**: `Clock` with `RealClock` and a deterministic `FakeClock`. `EventBus` with bounded per-subscriber queues, error isolation, NEVER_DROP backpressure for safety and state events, DROP_OLDEST for telemetry.
- **M5 Pure engine**: `step(state, event)`, with time from `event.ts_mono`. 55 behavior tests plus 5 hypothesis properties (validity, no advance without completion or skip, TimerFired never lost, repeat identity, determinism). Rules in `docs/engine_rules.md`.
- **M6 Simulators and scenarios**: scale, camera and voice simulators; WeightTracker; ArUco detector; mixing heuristic; deterministic intent parser; SpeechScheduler (preemption rules); SessionRuntime; Simulation harness; YAML DSL and runner. 16 scenarios, all passing.
- **M7 Log and replay**: self-contained JSONL log (schema v1, byte-deterministic), strict parser, replay with a first-divergence report, 8 golden logs with two regression tests each.
- **M8 Recipes**: chocolate chip cookies (18 steps) and pancakes (16 steps), grams computed from the density table, `_notes` on uncertain values, validator CLI.
- **M9 Console**: `python -m app.console` (text as the voice channel, `:`-commands drive the simulated kitchen), `--script`, `--log`. `make demo` runs both recipes end to end. E2E tests check completion and that the console's log replays identically.

Bugs found by the tests and fixed:
- "that's close enough" was parsed as a container override (found by a scenario).
- Ending a session mid-step left sensor phases set (found by the invariant checker).
- A slow trickle into a 6 g target was called "stop" at 5.1 g. The stability band now shrinks with tight tolerances; it now stops at 5.8–5.9 g (found by the cookie scenario).
- A tare at session start, before any scale reading, was silently ignored, so the empty bowl read as an overshoot. Early tares are now deferred (found by the cookie console run).

## Voice interface (V1–V8)
Plan: browser capture with AEC/NS/AGC, 16 kHz PCM over WebSocket, VAD, STT, intent (rules plus an optional LLM), TTS, speech queue, turn-taking. LLM fallback and Deepgram adapters are tested with fakes only: there are no API keys, and they're enabled only if the keys are set in `.env`.

- **V1 WebSocket audio pipeline (done)**:
  - Protocol spec in `docs/voice_protocol.md`, with backend and TS codecs sharing a test vector.
  - `VoiceConnectionHandler` and `VoiceSessionRegistry` handle hello/resume (60 s TTL), keepalive, mic-frame dedupe and gap fill, and queueing kept messages while detached.
  - FastAPI `/ws/voice` endpoint.
  - Browser module: capture with AudioWorklet, streaming resampler, framer, connection with backoff and resume, player, error classification.
  - Debug page.
  - Tests: 29 vitest, 20 pytest, and 3 real-Chromium tests with a fake mic.
  - Bugs the browser test caught: the worklet's batch was detached after transfer (length 0), so only one message ever went out; and a successful connect wiped the mic-permission error from the page.

- **V2 VAD and endpointing (done)**:
  - Silero VAD v5 on onnxruntime (vendored ONNX, MIT, no torch), with WebRTC VAD as the fallback and a scripted VAD for tests.
  - Endpointer with hysteresis, start/end/min/max/pre-roll settings, and per-utterance timing records (logged and sent as `metrics`).
  - `VoiceSettings` with `VOICE_*` environment overrides; `VoicePipeline` wired into `/ws/voice`.
  - Committed CC0 speech fixtures with ground-truth boundaries.
  - Network: the Sous_ChefAI environment now allows Hugging Face plus its CDN host for model downloads (`make models`).
  - Findings:
    - A synthesized "Done." is 230 ms of speech, so `min_utterance_ms` defaults to 150, not 250.
    - Piper's `lessac` voice has a restrictive dataset license, so the default assistant voice is CC0 `joe`.

- **V3 STT (done)**:
  - `STTProvider` interface with three providers: local faster-whisper (`base.en`, int8 CPU, CUDA auto-detected, about 370 ms per utterance), a Deepgram Nova-3 adapter (tested with a fake transport), and a fake for tests. A lazy loader keeps the model out of imports and CI.
  - Recipe- and step-aware biasing (initial prompt plus hotwords/keyterms).
  - Hallucination and garbage filter, applied centrally for every provider.
  - An STT worker queue keeps transcription off the audio path; transcripts and STT metrics go to the client.
  - A `voice-models` CI job (cached models) runs the `-m models` tests.
  - Findings:
    - Biasing turned "Done." from "Then" into "Done.".
    - The garbage filter originally ran only inside the providers, so a fake provider bypassed it; it's now applied centrally.

- **V4 Intent parsing (done)**:
  - **Engine additions** (additive): intents for what's next, how much, say it differently, slower/faster/louder/quieter, yes/no and cooking questions; `VoiceCommand.confidence`; a `QuestionAnswered` event; an `AdjustSpeech` action; engine-side confirmation of low-confidence skip, back and stop session.
  - **Layer 1 rules** (normalization, regex, rapidfuzz phrase bank): 100% on clean, polite and filler phrases, 92.6% on ASR-style errors (196 labeled phrases).
  - **Layer 2 Claude fallback** (structured outputs, `claude-opus-5-5` at low effort, server-side refusal fallbacks), tested only against the real SDK on a mock transport. It's disabled here (no key).
  - **IntentRouter**: self-hearing filter, barge-in whitelist; wired into the pipeline, including typed text from the debug page.
  - Fixes found along the way: a single contained word ("next") was matching `done`; a leading "um" broke the override regex; "how many minutes left" was parsed as a quantity question.
  - Golden logs regenerated (VoiceCommand now carries `confidence`).

- **V5 TTS and speech queue (done)**:
  - **Engine:** deterministic phrase variants (per-key rotation, `phrase_variation` flag), `verbosity` (terse/normal/detailed), "say it differently" (authored `Step.spoken_alternates` or the written instruction), session log schema v2 (v1 logs are rejected with a hint).
  - **TTS:** `TTSProvider` interface with Piper (local, CC0 voice), a Deepgram Aura adapter (tested with fakes) and a fake, plus an LRU audio cache.
  - **Normalization:** speech normalization for fractions, numbers, units and temperatures.
  - **`SpeechQueue`:** per-sentence playback units with browser playback reports (timeout fallback), the preemption, resume and stale rules, barge-in, rate and volume adjustment, speech listeners and metrics.
  - Rule refinement found by a test: an instruction arriving behind a queued cue no longer drops it ("Skipping this step." still plays before the next step).

- **V6 Turn-taking and echo (done)**:
  - `TurnManager` with full duplex, half duplex (gates mic during playback plus a 300 ms tail) and push-to-talk (release flushes the endpointer).
  - Barge-in stops playback at once; only stop/wait, pause and repeat are honored while the assistant speaks. Speech-queue listeners feed turn state and the self-hearing filter.
  - Echo self-test: chirp, mic recording in memory, cross-correlation and energy rise, then a mode recommendation. Settings messages switch modes.
  - Tests:
    - 16 unit and integration tests: full duplex ignores "skip" while speaking but honors "stop"; half duplex hears nothing during playback; echoed assistant text is dropped; push-to-talk; self-test for leaky and clean mics.
    - A browser self-test plumbing test. Fake mic only: real AEC can't be tested headless.

## In progress: RESUME HERE
Branch `wip/voice-v7-v8` has all drafts. `main` stops at V6 (green).

**Findings so far (V7):**
- In the first run, accuracy was the same at every SNR (about 85%). The failures were short words mispronounced by the synthetic **test voice** ("pause" heard as "test"). Two models (base.en, small.en) failed identically; the `joe` voice was recognized perfectly.
- The harness now uses two test-only voices (`ryan`, `amy`), rendered naturally and cached on disk, and reports per voice.
- Two parser bugs found from real STT output are fixed (with tests):
  - "That's what I'm talking about" was taken as a container override.
  - "Now," fuzzy-matched "no".
- Biasing experiments (48 clean + 48 10 dB clips): prompt+hotwords 83%/83%, hotwords only 90%/81%, commands-only prompt 88%/81%, none 88%/81%. The differences are within noise for this sample size.
- `small.en`: no better on short words, and about 2× slower (937–1301 ms per utterance vs 416–657 ms).
- Latency from the first run: p50 1042 ms, p95 1270 ms (target < 1500 ms met). With 400 ms end silence: p50 931 ms.

**Status of the remaining steps:**
1. A full `make voice-report` run (2 voices) was in progress. If `docs/voice_report.md` doesn't show the "By test voice" table with 48 phrases, rerun it (about 35 minutes).
2. Unverified drafts:
   - scenario `data/scenarios/17_cookies_by_voice_audio.yaml`;
   - console `--audio` mode (`data/console/pancakes_voice.txt`);
   - browser test `test_cookie_session_by_voice_through_the_browser`.

   Run `pytest -m models` and `make test-browser`, then fix the timings.
3. Then: `make ci`, `make fe-ci`, final docs (the voice_choices noise section, PROGRESS), merge into `main`, check CI, and write the final summary (defaults, latencies, manual mic and speaker tests).

## Next (later prompts)
- Real adapters behind the existing interfaces: HX711 serial scale, OpenCV ArUco and mixing features, STT/TTS.
- FastAPI session API plus WebSocket, React + Vite frontend.
- LLM recipe parsing, an ambiguous-intent fallback implementation (the `IntentFallback` hook exists), post-session notes.
- Real-time console mode. The console runs on simulated time and advances with `:wait`. This differs from the plan, which mentioned `--realtime`.

## Open questions (please verify)
1. **Densities**: 39 of 40 values are from memory and flagged `needs_verification`; see `docs/density_todo.md`. The King Arthur chart could not be fetched: a personal `Sous_ChefAI` cloud environment allowing the host was created, but the fetch tool still could not resolve it, and a direct download was blocked by the session's permission policy. Only water is derived rather than recalled.
2. **Recipe numbers**: from memory of the classic Toll House recipe and a common pancake ratio; see `docs/recipe_todo.md`. The pancake salt amount (1 tsp vs 1/4 tsp) is the most uncertain.
3. **Default salt**: should plain "salt" default to table salt (current) or to Diamond Crystal kosher?
4. **Scale resolution**: `scale_min_reliable_g` is 5 g, so vanilla (4 g) is confirmed by voice. Lower it if your load cell is reliable to 1 g.
5. **Mixing thresholds** (`MixingParams`) and the recipes' min/max mixing windows are tuning guesses. They need real camera footage.
