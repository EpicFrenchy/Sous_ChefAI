# Architecture

Sous Chef AI is a **pure, deterministic dialogue engine** surrounded by **edges** that do all the I/O.
Sensors and perception are behind interfaces with simulators, so the whole system runs and is tested
with no hardware.

## Data flow

```mermaid
flowchart LR
    subgraph Inputs["Inputs (real or simulated)"]
        SCALE["Load cell<br/>SerialScale (ESP32+HX711)<br/>/ SimulatedScale"]
        CAM["Camera<br/>Camera / SimulatedCamera"]
        MIC["Speech-to-text<br/>VoiceInput / SimulatedVoice"]
        CLOCK["Clock<br/>RealClock / FakeClock"]
    end

    subgraph Perception["Edge perception (heuristics live here)"]
        WT["WeightTracker<br/>median+EMA, stability, drift,<br/>bumps, lift, pour rate/ETA"]
        AR["ContainerRecognizer<br/>OpenCV ArUco, 1 s window,<br/>primary marker, registry"]
        MX["MixingCore<br/>flow + uniformity plateau,<br/>tuned per recipe (HEURISTIC)"]
        IP["Intent parser<br/>deterministic rules<br/>(+ optional LLM fallback)"]
    end

    BUS(("EventBus<br/>typed pub/sub<br/>per-type overflow policy"))

    subgraph Runtime["SessionRuntime (edge)"]
        RT["feeds events one at a time<br/>executes actions"]
        ENG["Engine: step(state, event)<br/>→ (state, actions)<br/>PURE: no I/O, no clock reads"]
    end

    subgraph Outputs
        TTS["SpeechOutput<br/>priority / preemption"]
        UI["Display (ShowStep)"]
        TIM["Timers via Clock.call_later"]
        LOG[("JSONL session log")]
    end

    SCALE --> WT --> BUS
    CAM --> AR --> BUS
    CAM --> MX --> BUS
    MIC --> IP --> BUS
    CLOCK -. stamps ts_mono / ts_wall .-> BUS
    BUS --> RT
    RT <--> ENG
    RT --> TTS
    RT --> UI
    RT --> TIM
    TIM -- TimerFired --> BUS
    RT -- Tare / Start/StopWeightTracking --> WT
    RT -- Start/StopMixingDetection --> MX
    RT -- every event + its actions --> LOG
    LOG -. replay: events into a fresh engine .-> ENG
```

## Layers

| Layer | Package | I/O? | Notes |
|---|---|---|---|
| Domain models | `app.domain` | no | Pydantic v2. Recipe, CompletionCondition, Event and Action unions. JSON Schemas in `docs/schemas/`. |
| Units and densities | `app.units` | reads `densities.json` | `grams_for` returns grams plus a confidence, or None. |
| **Engine** | `app.engine` | **never** | `step(state, event)`. Time comes only from `event.ts_mono`. Enforced by import-linter and an AST test. |
| Bus and clock | `app.events` | asyncio | Bounded per-subscriber queues. Safety and state events are never dropped. |
| Perception | `app.sensors`, `app.vision`, `app.voice` | yes | Interfaces, simulators and the edge heuristics. |
| Runtime | `app.runtime` | yes | Executes actions; the only place timers are scheduled. |
| Recipes | `app.recipes` | yes | Loader computes grams at load time; validator CLI. |
| Storage | `app.storage` | yes | JSONL log, replay. |
| Tooling | `app.scenarios`, `app.console` | yes | YAML scenarios, terminal console. |

## Where each design decision is enforced

| # | Decision | Enforced by |
|---|---|---|
| 1 | ArUco containers, not visual powder classification | `app/vision/markers.py` is the only container identification path (the simulator's `aruco.py` runs the same recognizer). No image classifier identifies loose ingredients. |
| 2 | Weight from load cell; volume to grams via a cited table | `data/densities.json` (every entry has `source`); `tests/unit/test_units.py::test_every_entry_is_cited_and_has_a_value` |
| 3 | Interfaces with simulators | `Scale`, `Camera`, `VoiceInput`, `SpeechOutput`, `Clock` protocols. All tests and the console use simulators. |
| 4 | Pure engine | import-linter contract (`make lint`); `tests/unit/test_engine_purity.py`; hypothesis determinism property |
| 5 | Templated speech; no LLM in the speaking path | All text comes from `app/engine/templates.py`. The LLM hook is only `IntentFallback`, which returns an intent, never words. |
| 6 | JSONL log, deterministic replay | `app/storage`; golden logs in `data/golden/`; console logs replay identically (`tests/scenarios/test_console.py`) |
| 7 | Honest about heuristics | See the table below |

## Reliable vs heuristic

| Signal | Status | Why / mitigation |
|---|---|---|
| ArUco tag identity | **Reliable** | Fiducial markers are designed for unambiguous detection. Presented after about 0.8 s of consistent sightings (80% of frames). Fails on full glare or a broken border (`docs/markers.md`). User can override by voice; overrides are logged. |
| Weight (load cell) | **Reliable** | It is a measurement. The edge filtering (median, stability band, overshoot hold) is tunable, and very small targets (a few grams) can read up to about 1 g low (see `weight_tracker.py`). Below 5 g the engine does not weigh at all. |
| Volume to grams | **Approximate** | Depends on the density table. Scooped vs spooned flour differs by about 20%. Every computed value carries a confidence. |
| Mixing done | **HEURISTIC** | A relative plateau of a uniformity signal while there is flow (`docs/mixing_detector.md`). Tuned per recipe; currently only on synthetic videos. The engine enforces min time, gives a time cue when vision can't judge, asks after max time, and logs `vision_inconclusive`. |
| Voice intent | **Rule-based** | Keyword and regex rules. Unknown phrases get a help prompt. An LLM fallback can be plugged in for intent only. |

## Determinism and replay
- The engine is a pure function, and the runtime processes one event at a time (`post` → `pump`, draining the bus after each).
- The `Simulation` harness advances a `FakeClock` in fixed ticks with a fixed order: timers, voice, raw events, scale, camera, then processing. All simulators are seeded.
- The session log embeds the recipe and config, and records each consumed event followed by its actions. `replay()` feeds the events into a fresh engine on a `FakeClock` and compares actions group by group.
- Golden logs are regression tests: if engine behavior changes, `test_scenario_still_produces_golden_log` fails. If the change is intended, run `make golden` and review the diff.

## Bus overflow policy
`NEVER_DROP` (backpressure: the publisher waits) applies to every safety event (`TimerFired`, `ScaleDisconnected`) and every
state-changing event. `DROP_OLDEST` applies only to superseded telemetry (`PourProgress`, `WeightStable`, `MixingPlateau`).
Handler exceptions are isolated per subscriber and counted. See `app/events/bus.py`.

## Voice interface
The browser captures audio with echo cancellation, noise suppression and AGC, and streams 16 kHz PCM
over `/ws/voice` (`docs/voice_protocol.md`). `VoiceSession` (`app/voice/session.py`) runs:

```mermaid
flowchart LR
    MIC["Browser mic<br/>AudioWorklet 16 kHz"] -->|PCM frames| TURN["TurnManager<br/>duplex / PTT gate"]
    TURN --> VAD["Silero VAD +<br/>endpointer"] --> STT["faster-whisper<br/>(biased)"] --> FILT["garbage +<br/>self-hearing filter"]
    FILT --> INT["intent rules<br/>(+ optional Claude)"] --> BARGE["barge-in policy"] -->|VoiceCommand| ENG["Engine (pure)"]
    ENG -->|Speak| SQ["SpeechQueue<br/>priorities, per-sentence"] --> TTS["Piper TTS<br/>+ cache"] -->|PCM| SPK["Browser player"]
    SPK -->|playback started/ended| SQ
    SQ -->|speaking| TURN
```

LLMs never produce instruction speech: the optional Claude fallback only classifies intents and answers
side questions, which the engine speaks as `QuestionAnswered` without changing state.

## Scale
ESP32 + HX711 firmware (`firmware/`) streams NDJSON over USB serial (`docs/scale_protocol.md`).
`SerialScale` auto-detects the port, reconnects, and yields `ScaleReading`s with `grams=None`
heartbeats during outages; `WeightTracker` turns them into weight events. Hardware and
calibration: `docs/hardware.md`. Without hardware, `SimulatedScale` (harness) or the firmware
emulator (`app/sensors/emulator.py`, `cli --sim`) stand in.

## Sensors end to end
`SensorFusion` (`app/fusion/hub.py`) is the only path from sensors to the engine, in simulation
and on hardware. `LiveSession` (`app/dashboard/live.py`) wires the hardware path on the real
clock:
- `SerialScale` (or the firmware emulator) feeds the fusion layer;
- the webcam feeds `VisionPipeline` with `ContainerRecognizer` and `CameraMixingDetector`;
- fusion feeds the runtime and the engine.

`/ws/sensors` streams it, or a simulated cookie session, to `frontend/sensors.html`
(`make sensors-dev SIM=1|0`). Race rules and log signal rates: `docs/engine_rules.md` §8.

## Not built yet
The React cooking UI (the voice and sensor debug pages exist),
and LLM-based recipe parsing and post-session notes. Each slots in behind an existing interface.
