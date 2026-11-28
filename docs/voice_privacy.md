# Voice privacy

| Data | Where it goes | Written to disk? |
|---|---|---|
| Raw microphone audio | Browser → backend over the WebSocket, then VAD and STT in memory | **No**, unless `SESSION_RECORDING=true` (then one WAV per utterance under `SESSION_RECORDING_DIR`, default `sessions/recordings/`) |
| Echo self-test recording | Memory only, discarded after analysis | No |
| Transcripts (text) | Shown on the page; included in the session log if enabled | Only in the JSONL session log, and only if `SESSION_LOG_DIR` is set |
| Assistant TTS audio | In-memory LRU cache | No |
| Cloud STT (Deepgram, opt-in) | Each utterance is sent to Deepgram | Subject to Deepgram's retention terms |
| LLM fallback (opt-in, needs a key) | Unclassified utterance text plus recipe context sent to Anthropic | Subject to Anthropic's retention terms |

Defaults: local STT/TTS, no recording, no session log, and the LLM is off without a key. So by default
nothing about the user's voice leaves the machine or touches disk.
