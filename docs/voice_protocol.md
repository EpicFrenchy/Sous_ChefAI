# Voice WebSocket protocol (v1)

One WebSocket per browser tab: `ws://HOST/ws/voice` (or `wss://` behind HTTPS). The optional query
parameter `?recipe=NAME` picks the recipe for a new session.

Audio capture and playback happen **in the browser**. `getUserMedia` runs with `echoCancellation`,
`noiseSuppression` and `autoGainControl` on. The backend receives 16 kHz mono PCM, sends TTS audio
back, and learns from the browser when playback actually starts and ends.

Implementations: `backend/app/voice/protocol.py` (server) and `frontend/src/voice/protocol.ts` (client).
Both are tested against the same vectors.

## Binary frames
Every binary message has a 12-byte little-endian header followed by the payload.

| Offset | Size | Field | Meaning |
|---|---|---|---|
| 0 | u8 | `kind` | `1` = MIC_PCM (client → server), `2` = TTS_PCM (server → client) |
| 1 | u8 | `flags` | bit 0 `LAST`: last TTS chunk of an utterance. Bit 1 `MUTED`: the mic is gated on the client, so the payload is silence |
| 2 | u16 | reserved | `0` |
| 4 | u32 | `seq` | Per-kind counter in each direction. Starts at 0, increments by 1 per frame, wraps at 2³² |
| 8 | u32 | `ref` | MIC: client capture time in ms (`performance.now()` truncated). TTS: utterance id |

Payload: signed 16-bit little-endian mono PCM.
- **MIC_PCM**: 16 000 Hz, exactly **320 samples (20 ms, 640 bytes)** per frame. The browser
  resamples from the device rate (usually 48 kHz) in a streaming resampler with an anti-alias low-pass filter.
- **TTS_PCM**: at the `sample_rate` given in the preceding `speak` message, ≤ 100 ms per chunk.

The server ignores mic frames whose `seq` it has already seen (duplicates after a reconnect). It
counts gaps and fills them with silence, so VAD timing stays correct.

## JSON messages
Text frames carry one JSON object with a `type` field.

### Client → server
| type | Fields | Purpose |
|---|---|---|
| `hello` | `protocol` (=1), `session_id` (string or null), `sample_rate` (16000), `frame_samples` (320), `client` | First message. A known `session_id` resumes that session |
| `ping` / `pong` | `t` (sender clock, ms) | Keepalive and round-trip time |
| `playback` | `event`: `started` \| `ended` \| `interrupted`, `utt_id`, `t` | The browser reports what the speaker is actually doing. Drives turn-taking |
| `ptt` | `pressed` (bool) | Push-to-talk button |
| `settings` | any of `duplex` (`full` \| `half`), `ptt` (bool), `verbosity`, `voice`, `rate`, `volume` | Change settings |
| `text` | `text` | A typed utterance; it takes the same path as a transcript (debug) |
| `selftest` | `action`: `start` | Run the echo self-test (V6) |

### Server → client
| type | Fields | Purpose |
|---|---|---|
| `welcome` | `protocol`, `session_id`, `resumed`, `sample_rate`, `frame_samples`, `keepalive_s`, `resume_ttl_s` | Reply to `hello` |
| `ping` / `pong` | `t` | Keepalive |
| `level` | `dbfs`, `peak_dbfs` | Server-side mic level at about 5 Hz (shows that audio really arrives) |
| `vad` | `speaking`, `prob` | Voice activity changes |
| `state` | `turn` (`listening` \| `user_speaking` \| `processing` \| `assistant_speaking`), `duplex`, `ptt` | Turn-taking state |
| `transcript` | `utt`, `text`, `final`, `confidence`, `stt_ms` | Recognized speech |
| `intent` | `utt`, `intent`, `slot`, `confidence`, `layer` (`rules` \| `llm`), `accepted`, `reason` | Parsed intent and whether it was acted on |
| `speak` | `utt_id`, `text`, `priority`, `key`, `sample_rate`, `sentence`, `sentences` | One sentence (`sentence` of `sentences`) of an engine utterance. TTS audio follows as TTS_PCM frames with `ref = utt_id`. `text` is the display text; the audio is the speech-normalized form |
| `volume` | `gain` | Playback gain for TTS (after "louder" / "quieter") |
| `speak_end` | `utt_id` | All audio for `utt_id` has been sent |
| `stop_audio` | `utt_ids` (list, or null for all), `reason` | Stop playing now (preemption or barge-in) |
| `step` | `order`, `total`, `text` | Current recipe step, for display |
| `metrics` | `name`, `ms`, plus extra fields | Latency numbers (end-of-speech to transcript, intent, first audio) |
| `error` | `code`, `message`, `fatal` | See the error codes below |

## Keepalive
- The client sends `ping` every **10 s**. The server answers with `pong` and also sends its own `ping` every 10 s.
- If either side receives nothing for **30 s**, it treats the connection as dead (checked on each 10 s keepalive tick, so detection takes 30–40 s): the client reconnects and the server detaches the session.

## Reconnect and resume
- The client reconnects with exponential backoff: 0.5 s, doubling each time, capped at 10 s, with ±20% jitter. The delay resets after the connection has been up for 30 s.
- On reconnect the client sends `hello` with the `session_id` it got in `welcome`.
- The server keeps a detached session for **60 s** (`resume_ttl_s`). Engine state, timers and the speech queue keep running server-side, and timer alerts that fire while detached are queued.
- Resuming inside the TTL gives `welcome.resumed = true`. The server sends the current `step`, and SAFETY alerts that fired while disconnected are spoken again. Otherwise a new session starts (`resumed = false`).
- TTS audio that was in flight at the disconnect counts as interrupted. The client can say "repeat".
- The mic `seq` keeps counting across reconnects, so duplicates are detectable.

## Error codes
| code | fatal | Meaning |
|---|---|---|
| `bad_message` | no | Unparseable JSON, unknown type, or a malformed binary frame. It is ignored |
| `bad_audio_format` | yes | Wrong frame size, sample rate or protocol version. Close code 4000 |
| `no_hello` | yes | Audio or messages arrived before `hello`. Close code 4000 |
| `unknown_recipe` | yes | `?recipe=` was not found |
| `stt_failed` | no | Speech recognition failed for an utterance (for example, the model isn't downloaded). `message` is one plain sentence with the fix. Sent once per failed utterance |
| `tts_failed` | no | The assistant's voice couldn't be synthesized. `message` says why; sent at most once every 10 s |

Client-side error states, shown on the debug page: `permission_denied`, `no_device`,
`device_busy`, `device_lost` (track ended), `insecure_context` (not HTTPS or localhost),
`unsupported` (no AudioWorklet), `disconnected` (while reconnecting).
