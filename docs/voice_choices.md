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
