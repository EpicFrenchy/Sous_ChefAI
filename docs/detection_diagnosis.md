# Why an ingredient was "detected" on an empty table

Report: with the camera pointed down at an empty wooden table (with hands and an AirPods case
in view), the app said the ingredient was on the camera and added it at once.

**Short answer:** the marker detector is not at fault. It finds nothing on an empty table. The
product never fed your camera to it. The setup screen starts **simulated** sessions by default,
and in simulation an "autopilot" shows the expected container to a *simulated* camera one second
after the engine asks for it. Two engine shortcuts also let an ingredient through with no evidence
at all. Reproduced by `backend/tests/e2e/test_empty_table.py`, where three tests are marked
`xfail(strict=True)` until Milestone 1 fixes them.

## The path, frame to screen

| Stage | What happens | Real camera involved? |
|---|---|---|
| Browser camera (`getUserMedia`) | Opened by the setup check, then shown on the live screen as a `<video>` preview | yes, preview only |
| Browser → server | Nothing. The product app never opens `/ws/camera` (0 references in `frontend/src/app/`). Only the separate sensors dashboard streams frames | **no** |
| Server camera | Simulated mode: `SimCamera` (`app/vision/sim_camera.py`) produces synthetic marker detections. "Real scale" mode: the *server's* webcam index 0 (`SOUS_CHEF_CAMERA`, `api/routes/sessions.py:110-111`), not the camera you are holding | no / a different camera |
| Detector | `ContainerRecognizer` (`app/vision/markers.py`): ArUco DICT_4X4_50 with a stability window | — |
| Fusion → engine | `SensorFusion` posts `ContainerPresented` → `weight.on_container` → "Got the X. Pour it into the bowl." | — |
| Screen | `/ws/cook` snapshot: step card, detection boxes (simulated ones in sim mode) | — |

## Causes, with evidence

### A. Simulated by default, with an autopilot that "shows" the expected container
- `frontend/src/app/pages/record/Setup.tsx:76`: the mode defaults to `"sim"` unless the URL says otherwise.
- `Setup.tsx:125`: the autopilot defaults to `"hands"`. `Setup.tsx:129` sends `camera: camOk || mode === "sim"`, so a simulated session claims a camera even when yours failed.
- `backend/app/api/routes/sessions.py:53`: `StartIn.autopilot = "hands"`.
- `backend/app/cooking/session.py:193-195`: on `ExpectContainer` the autopilot schedules `sim.camera.show(tag, …)` one second later.

Session log from a session started exactly as the setup screen starts one (`granulated sugar`, marker 11):

```
{"actions": [... "Now the granulated sugar ..." ...], "kind": "actions", "seq": 20}   ← asks at t≈34.7
{"data": {"primary": null}, "kind": "signal", "name": "marker_frame", "t": 34.8}
...
{"data": {"primary": 11},   "kind": "signal", "name": "marker_frame", "t": 35.8}   ← autopilot "shows" it
...
{"event": {"confidence": 1.0, "label": "granulated sugar", "source": "vision", "tag_id": 11,
           "ts_mono": 36.5, "type": "container_presented"}, "kind": "event", "seq": 21}
{"actions": [{"text": "Got the granulated sugar. Pour it into the bowl.", ...}, {"type": "tare"}, ...]}
```

The event is labelled `"source": "vision"` although no camera frame was involved: the simulated
marker frames go through the real recognizer, so the label looks like real evidence.

### B. Your camera's frames never reach the detector
- The product live screen (`frontend/src/app/pages/record/Live.tsx`) only previews the camera.
  `grep -rn "ws/camera" frontend/src/app` → 0 results.
- `/ws/camera` (`backend/app/api/camera_ws.py:28-35`) feeds one global `BrowserStreamSource`
  that only the sensors dashboard uses.
- So in a product session **0 frames per second** from your camera reached any detector.
  For comparison, the real pipeline on an empty-table video runs at about 31 fps in this
  container (`test_real_detector_on_an_empty_table_produces_nothing` prints the rate).

### C. An ingredient without a tag skips the container check entirely
- `backend/app/engine/flow.py:136-151`: `if ing.container_tag_id is not None: … AWAIT_CONTAINER
  … else: begin_pour(tx, plan)`. Untagged ingredients (all imported recipes, butter in the cookie
  recipe) go straight to pouring. The same log shows butter: `"Stop. That's 227 grams."` with no
  container event at all.
- `backend/tests/unit/test_engine.py::test_untagged_ingredient_starts_pour_directly` even asserts
  this behaviour.

### D. "Camera lost" + a generic word counts as confirmation
- `backend/app/engine/handlers/weight.py:230-246` (`continue_without_camera`) starts the pour
  with only a `container_unverified` note.
- It is reached from "continue" (`handlers/voice.py:209`) **and from "done"**
  (`handlers/voice.py:240`). The live screen's **Next button sends "next"**, which the session maps to
  "done" (`backend/app/cooking/session.py:165`). In a session without a working camera, pressing
  Next "confirms" the ingredient.

## Your four questions
1. **Is a simulator or mock vision source running by default?** Yes. Simulated mode is the
   default (A), and its autopilot presents the expected marker. There is no silent fallback from
   a failed real camera to the simulator, but a simulated session claims a camera even when yours
   failed (`Setup.tsx:129`).
2. **Does the frontend emit its own "ingredient seen" events or auto-advance after a timeout?**
   No. It sends only button commands. But its Next button is "done", which confirms an ingredient
   while the camera is lost (D). `?autopilot=full` (demos and tests) makes the server say "done"
   by itself.
3. **Does the engine treat a missing or empty detection as satisfied?** An empty detection list
   produces no events, which is correct. But a missing *tag* skips the check (C), and a missing
   *camera* plus "continue"/"done" is accepted (D).
4. **Are real camera frames reaching the detector?** Not in product sessions: 0 fps (B). The
   detector itself handles about 31 fps here and reports nothing on the empty-table video.

## Reproduction (`backend/tests/e2e/test_empty_table.py`)
- Frames: your recording `backend/tests/fixtures/empty_table_with_hands.webm` if present, else a
  synthetic video (`app/vision/synthetic.py: empty_table_video`). It shows wood grain, a blown-out
  glare patch, two skin-coloured hands moving and a white box being nudged, with no tag.
- `test_real_detector_on_an_empty_table_produces_nothing`: passes. The video goes through
  `VideoFileSource` → `VisionPipeline` → `ContainerRecognizer` with zero events.
- `test_default_session_confirms_nothing_without_a_marker`: **xfail** (A).
- `test_untagged_ingredient_is_not_poured_without_confirmation`: **xfail** (C).
- `test_lost_camera_plus_continue_is_not_a_confirmation`: **xfail** (D).

## What Milestone 1 changes
Real camera by default, streamed to the server and run through the detector per session; the
simulated mode becomes explicit and visibly labelled, and its confirmations are tagged
`simulated`; untagged ingredients and a lost camera wait for a real detection or an explicit,
logged manual confirmation; ingredient events only from N consecutive frames of the expected
marker.
