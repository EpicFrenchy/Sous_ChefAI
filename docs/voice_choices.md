# Voice choices: defaults, tradeoffs, licenses

Every setting below lives in `backend/app/voice/config.py` (`VoiceSettings`) and can be overridden
with an environment variable `VOICE_<NAME>`, for example `VOICE_END_SILENCE_MS=400`.

## VAD and endpointing (V2)
| Setting | Default | Why |
|---|---|---|
| `vad` | `silero` | Silero VAD v5 (neural network) is far more robust to kitchen noise than WebRTC's GMM VAD. It runs on onnxruntime, so no torch (a 2.5 GB wheel) is needed. The 2.2 MB model is vendored (MIT). `webrtc` is the fallback. |
| `start_threshold` / `end_threshold` | 0.5 / 0.35 | Hysteresis: the start is strict, but mid-word dips don't end the utterance. |
| `start_ms` | 64 | Speech must last two Silero windows, so clicks don't open an utterance. |
| `end_silence_ms` | 500 | The biggest single contributor to response latency. Shorter feels snappier but cuts people off mid-sentence ("no, this is… flour"). See `docs/voice_report.md`. |
| `min_utterance_ms` | **150** | A synthesized "Done." is only about 230 ms of speech, so the planned 250 ms would have thrown away the most common command. |
| `max_utterance_ms` | 8000 | Commands are short. This bounds STT cost if noise keeps the VAD open. |
| `pre_roll_ms` | 300 | Audio kept before onset so the first syllable ("**re**peat") isn't clipped. |

VAD is a **heuristic**. A running tap, a mixer, or the assistant's own voice can register as
speech. The later stages (STT garbage filter, self-hearing filter, turn-taking) exist because of that.

## Models and licenses
| Model | Used for | License | Notes |
|---|---|---|---|
| Silero VAD v5 (`silero_vad.onnx`) | VAD | MIT | Vendored in `backend/app/voice/models/` |
| faster-whisper `base.en` (CTranslate2) | Local STT | MIT (Whisper weights) | Downloaded by `make models` |
| Piper `en_US-joe-medium` | **Assistant voice (default)** | Dataset: **CC0** | Safe to ship, and used for committed test fixtures |
| Piper `en_US-ryan-medium` | Simulated *user* in tests and the noise harness | Dataset: CC BY-NC-SA 4.0 | Generated at test time only; never committed or shipped |

I avoided `en_US-lessac` (Piper's most common default) because its training data
(Blizzard 2013) has a restrictive research license.

Models are downloaded from Hugging Face with `HF_HUB_DISABLE_XET=1`: plain CDN downloads, so
restricted networks only need to allow `huggingface.co` and its CDN hosts.

## Speech-to-text (V3)
| Setting | Default | Notes |
|---|---|---|
| `stt` | `whisper` | Local faster-whisper. `deepgram` is the cloud adapter, used only when `DEEPGRAM_API_KEY` is set. `fake` is for tests. |
| `whisper_model` | `base.en` | `tiny.en` is faster and less accurate; `small.en` is more accurate and about 3× slower on CPU. See the comparison in `docs/voice_report.md`. |
| `whisper_compute_type` | `int8` | On CPU. With `device=auto` and a CUDA GPU present, it switches to `float16`. |
| `whisper_beam_size` | 1 (greedy) | Commands are short; beam search adds latency for little gain. |

**Biasing.** Whisper gets an `initial_prompt` listing the command words and the active recipe's ingredient
names, with the current step's ingredient first, plus faster-whisper `hotwords`. Measured on the fixtures:
without the prompt, a synthesized "Done." came out as **"Then"**; with the prompt, as "Done.". Deepgram uses
`keyterm` parameters (Nova-3) for the same purpose.

**Garbage filter** (`app/voice/stt/filters.py`). This rejects:
- empty text and text with no letters (`♪`, `...`);
- known Whisper hallucinations on silence or noise ("thanks for watching", "you", "[Music]", lone fillers);
- low-confidence decoder statistics: no-speech probability > 0.6 with avg logprob < −1, any avg logprob < −1.5, or compression ratio > 2.4.

The text checks run for every provider, centrally in the pipeline; the statistics checks are Whisper-only.

### Local vs cloud
| | Local faster-whisper (`base.en`, int8, 4 CPU threads) | Deepgram Nova-3 (adapter) |
|---|---|---|
| Latency | About 370 ms per utterance, nearly constant (Whisper pads to 30 s). Measured. | One HTTPS round trip plus processing per utterance. **Not measured** (no key in this project). Network-dependent. |
| Cost | Free after download (141 MB model). Uses about 1 CPU core-second per utterance. | Billed per audio minute; see Deepgram's pricing page. Commands are short, but every utterance (including noise that passes VAD) is billed. |
| Privacy | Audio never leaves the machine. | Each utterance is sent to a third party; check their data-retention terms before enabling. |
| Accuracy | Good on clean commands; degrades in noise (see `docs/voice_report.md`). Biasing helps. | Generally strong in noise, with key-term boosting. Not benchmarked here. |
| Offline | Yes | No |

**Default: local**, for privacy and for predictable latency without a network dependency. The engine
logic doesn't care which provider is used: both return the same `Transcript`.

## Intent parsing (V4)
**Layer 1, rules** (`app/voice/intents.py`, deterministic, about 1 ms):
1. Normalize: contractions, punctuation.
2. Structured regexes: timers, "no, this is X" overrides, "how much X", cooking questions.
3. Strip fillers and politeness.
4. Match against a phrase bank: exact match, fuzzy ratio (also with spaces removed, for "reap eat that"), or containment of a bank phrase covering at least 40% of the utterance.
5. Accept at a score of at least 80; confidence = score / 100.

Known Whisper mishearings ("dun", "then" for "done") are listed explicitly.

| Category in `tests/intent_phrases.yaml` (196 phrases) | Accuracy |
|---|---|
| clean (gate ≥ 95%) | **100%** (133/133) |
| polite | 100% (19/19) |
| filler | 100% (15/15) |
| ASR-style errors | 92.6% (25/27): misses "resoom" and "close in off" |

Caveat: the phrase bank and the labeled set were written by the same author, so "clean" accuracy is
optimistic. The noise harness (`docs/voice_report.md`) measures accuracy on real STT output instead.

**Layer 2, Claude** (`app/voice/llm_fallback.py`):
- **When it runs:** only for utterances layer 1 can't classify, and cooking questions. It has a 2.5 s timeout and no retries, so deterministic commands never wait on it.
- **Request:** a strict JSON schema with an enumerated intent list (structured outputs). Model `claude-opus-5-5` at `effort: low` (`VOICE_LLM_MODEL` to change; a smaller model would answer faster). Server-side refusal fallbacks are on (`fallbacks: "default"`).
- **Off without credentials:** disabled unless `ANTHROPIC_API_KEY` or `ANTHROPIC_AUTH_TOKEN` is set. This project has no key, so the layer is tested only against the real SDK on a mock HTTP transport. Its live latency and quality are **unmeasured**.

**Safety rules:**
- Confirmation of low-confidence skip, back and stop session happens in the engine (see `docs/engine_rules.md` §10).
- Barge-in whitelist: stop/wait, pause, repeat.
- Self-hearing filter: transcripts of 3 or more words that fuzzily match recent assistant speech (partial ratio ≥ 88, within 15 s) are dropped. Short transcripts are dropped only if they equal a whole assistant sentence while it is speaking or within 1.5 s after.
