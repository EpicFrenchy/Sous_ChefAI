# Audio check

When the assistant can't hear you or you can't hear it, run the check. It tests each part of
the voice path in order and stops at the first broken one, with the reason and the fix.

- **In the browser:** Settings → Voice → **Test audio**, or open `/audio-check` (no sign-in
  needed). This is the only way to test the microphone, the browser's permissions and the
  speaker on the device you cook with.
- **On the computer running the app:** `make audio-check` tests the server side from the
  terminal and saves the test sentence to `audio-check.wav` so you can play it yourself.

## What each step tests

| # | Step | Fails when | Usual fix |
|---|---|---|---|
| 1 | Microphone permission | Page isn't https:// or localhost; permission denied; no mic; mic busy; the browser kept audio off (AudioContext suspended) | Use https on phones (see `dev_https.md`); allow the mic in site settings; close other apps; tap Run again |
| 2 | Microphone level | Peak stays at or below −85 dBFS (digital silence: muted or wrong input), or below −45 dBFS (too quiet) | Unmute, pick the right input, move closer |
| 3 | Connection to the voice server | `/ws/voice` doesn't open or never answers the hello | Start the backend; with `make dev` use port 5173; some proxies and tunnels block WebSockets |
| 4 | Voice models on the server | Whisper or the Piper voice isn't downloaded (or the Deepgram key is missing) | `make models`, then restart |
| 5 | Speech recognition | The server reports `stt_failed`, or recognizes no words from what you said | Fix step 4; speak clearly when asked |
| 6 | The assistant's voice | The server reports `tts_failed`, or sends no audio | Fix step 4; run `make audio-check` |
| 7 | Playback on this device | Audio is off in the tab, the player never starts, or you answer that you heard nothing | Tap Run again; volume and output device; on iPhone the Ring/Silent switch mutes web audio |

`make audio-check` steps: Python packages, voice models, TTS (synthesizes a sentence), STT
(transcribes "what's next" spoken by a test voice), and a real `/ws/voice` round trip (hello,
spoken reply, transcript from microphone frames). The exit code is 1 if any step fails.

## Problems this check found, and what was changed

- **Missing models were silent.** Without `make models`, the server logged an exception for
  every utterance and every sentence, and the browser just went quiet. Whisper also tried to
  download itself from Hugging Face in the middle of a session (a hang without network). Now
  `make setup` downloads the models, the server warns at startup when they're missing, Whisper
  fails fast (set `VOICE_ALLOW_DOWNLOAD=1` for the old behaviour), and failures reach the browser
  as `stt_failed` / `tts_failed` errors, which the live screen shows with a link to this check.
- **Audio switched off by the browser.** Browsers start audio *suspended* unless it is turned
  on during a tap; Safari on iPhone and iPad is strict about it. The live screen created its
  AudioContext outside a tap, which leaves both the mic and the voice silent there. Now one
  shared AudioContext is turned on at the first tap anywhere in the app (and by Start cooking);
  the live screen shows "Tap to turn on sound" if it is still off; and the player no longer
  reports speech as started while audio is off (the server's turn-taking relied on that).
  Headless Chromium can't reproduce this (it always starts audio), so it is covered by unit
  tests with a fake suspended AudioContext; check it on a real phone.
