# Sous Chef AI

A voice cooking assistant that walks you through a recipe one step at a time. It uses a kitchen scale under the bowl, printed tags on your containers, a mixing heuristic, voice commands and timers.

Everything runs locally with free tools. There are no paid keys:

- Whisper for speech-to-text;
- Piper for text-to-speech;
- OpenCV ArUco for tags;
- rule-based intents.

Claude and Deepgram are optional extras that stay off without a key.

## Run it

```bash
make setup
```

```bash
make dev
```

Then open http://localhost:5173. `make console` runs a typed session in the terminal, and `make demo` runs both recipes from scripts.

## Container tags: how the app knows what you hold up

The app never guesses an ingredient from how it looks. Sugar and salt look the same. It knows a container only by the printed **ArUco tag** stuck on it, and only after it has seen that tag steadily for about a second.

### 1. Print the tags

Print from **Settings → Containers → Print markers (PDF)**, or from the command line:

```bash
uv run --project backend python tools/make_tags.py --size-mm 50 --label 11=sugar --label 1=flour
```

- Print at **100 % scale** (not "fit to page"), on **matte** paper. Glossy paper reflects the kitchen lights and hides the tag.
- Tags must be **at least 4 cm** across; the tool refuses smaller ones. 5 cm is better.
- Cut along the outer line and **keep the white border** around the black square. The detector needs it.

### 2. Stick them on the containers

- Stick each tag **flat** on the side of the container that faces the camera when you hold it up, not on a curved edge.
- Use one tag per container. Don't cover it with tape that shines.
- When the app asks for an ingredient, hold the container up to the camera with the tag facing it, and keep it still for a second.

### 3. Register them

Go to **Settings → Containers**, then for each tag enter its number (printed under the tag) and what the container holds. Your entries replace the built-in defaults in `data/containers.json`. The "What the camera reads" list shows the result.

### 4. Check them with `/camera-test`

Open **http://localhost:5173/camera-test** (signed in) and point your camera at the table. The page outlines every tag it sees and names it: "Detected: #11 granulated sugar", "#33 (not registered)", or "Nothing detected". It also warns about **glare** and darkness, and shows the frame rate.

If a tag isn't outlined here, it won't be recognized while cooking. Fix the light, the angle or the print first. See `docs/markers.md` for more tips.

## What is real and what is simulated

| | Real | Simulated |
|---|---|---|
| **Camera** | Default. Your browser's camera streams to the server, and only tags seen in consecutive frames count. | `?vision=simulated` on the setup page, or `VISION_MODE=simulated`. An autopilot "shows" the expected container. The screen says **SIMULATED** and every log line is tagged. |
| **Scale** | A USB serial scale (`firmware/`), found automatically. | Used when no scale is connected. Bannered **SIMULATED**. It only pours *after* a real tag confirmation, so it never stands in for detection. |
| **Voice** | Whisper (speech-to-text) and Piper (text-to-speech) on your machine. Run `make models` once. | Typed commands in the console, or a fake microphone in tests. |

**Manual mode** (`?vision=manual` or `VISION_MODE=manual`): you confirm each ingredient with the button or by saying "this is sugar". These confirmations are logged as manual.

**Rules the app follows:**

- Nothing is confirmed without positive evidence.
- An empty table, a lost camera or silence never counts as "got the sugar".
- An ingredient with no tag waits until you confirm it yourself.

**Voice timers.** Steps like "beat for 3 minutes" wait for you to say **start**. Then:

- **wait** or **pause** freezes the time left: "Okay, waiting until you resume."
- **resume** carries on from where it stopped.
- When the time is up, a chime plays and the app says "Time's up."

Oven timers keep running in parallel. The camera's mixing check is a heuristic, so it only suggests: "This looks mixed. Say done when you're happy."

## Tests

```bash
make ci
```

Lint, types and every backend test (unit, property, scenario, golden replay, e2e, and real-Chromium browser tests with a fake camera and microphone). Tests that need models or PostgreSQL skip cleanly when those are missing.

```bash
make fe-ci
```

Frontend typecheck, lint, Vitest and build.

```bash
make scenarios
```

Runs every YAML scenario.

The detection tests live in:

- `backend/tests/e2e/test_m5_detection.py`: rendered tags under rotation, blur, glare and occlusion; the empty table, hands, a white object, the wrong tag and an unregistered tag; and a video through the whole pipeline that confirms exactly once.
- `backend/tests/e2e/test_empty_table.py`
- `backend/tests/unit/test_markers.py`

## More

- `CLAUDE.md`: design decisions and the repo map.
- `docs/architecture.md`
- `docs/engine_rules.md`
- `docs/markers.md`
- `docs/detection_diagnosis.md`: why the old build "detected" an empty table.
- `PROGRESS.md`: status.
