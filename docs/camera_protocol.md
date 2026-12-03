# Browser camera protocol (version 1)

`/ws/camera` lets a browser tab act as the camera: it captures with `getUserMedia`, encodes
JPEG frames on a canvas, and sends them over a WebSocket. The server decodes them in a thread pool
(`BrowserStreamSource`, `backend/app/vision/camera.py`) and feeds the vision pipeline. A laptop or
USB webcam attached to the machine running the backend (`WebcamSource`) needs none of this; this
path is for a phone or tablet propped over the bowl, or a remote setup.

Codecs: `backend/app/vision/camera_protocol.py` and `frontend/src/camera/protocol.ts`. Both are
tested against `data/fixtures/camera_frame_vector.json`. Change all three together.

## Handshake (JSON text messages)
1. Client → server, first message:
   ```json
   {"type":"hello","protocol":1,"width":640,"height":480,"fps":10}
   ```
2. Server → client:
   ```json
   {"type":"welcome","protocol":1,"fps":10,"max_bytes":524288}
   ```
   `fps` is the rate the client should send at. A bad hello gets
   `{"type":"error","code":"bad_hello",...,"fatal":true}` and close code 4000.

## Frames (binary messages, client → server)
| Offset | Size | Field |
|---|---|---|
| 0 | u8 | version (1) |
| 1 | u8 | kind (1 = JPEG) |
| 2 | u16 LE | reserved (0) |
| 4 | u32 LE | sequence number (wraps) |
| 8 | f64 LE | capture time, client milliseconds (`performance.now()`) |
| 16 | … | JPEG bytes (must start with `FF D8`) |

A frame is at most **512 KiB**. 640×480 at quality 0.7 is typically 30–60 KB. Malformed frames
get a non-fatal `{"type":"error","code":"bad_frame",...}` and are skipped.

The server timestamps frames on arrival with its own clock; the client capture time is kept
for latency diagnostics only (the clocks are not synchronized).

## Rate control (server → client)
```json
{"type":"rate","fps":2}
```
The server's adaptive rate (`AdaptiveRate`, `backend/app/vision/pipeline.py`) asks for **2 fps
while nothing moves** and **10 fps** after motion or while a step needs vision (a container is
expected, mixing is armed). Rates are clamped to 0.5–15 fps. Clients should also skip a frame
rather than queue it when the socket is backed up (`bufferedAmount`), as `CameraStream` does.

## Camera test page (`/ws/camera?purpose=test`)
The `/camera-test` page uses the same handshake and frames, on a connection of its own (sign-in
required; close code 4001 without it). Nothing is confirmed and no cooking session is involved:
each frame goes through the cooking detector (`ArucoDetector`) and the server answers with

```json
{"type":"detections","seq":12,"frame_size":[640,480],
 "markers":[{"id":1,"corners":[[x,y],[x,y],[x,y],[x,y]],"ingredient":"all-purpose flour","label":"FLOUR"}],
 "quality":{"brightness":131.2,"glare_fraction":0.004,"glare":false,"dark":false},
 "fps":7.9,"ms":6.3,"dropped":0}
```

- `markers`: only ArUco tags (DICT_4X4_50). `ingredient` and `label` are `null` for a tag that is
  not registered (`data/containers.json` overridden by the user's Settings → Containers).
  Anything that is not a tag produces nothing.
- `fps`: frames actually analysed per second (last 2 s); `ms`: analysis time of this frame;
  `dropped`: frames replaced by a newer one while the server was busy.
- `quality`: the same glare/dark heuristic the live screen warns with.
- The server asks for at most 8 fps. A frame that cannot be decoded gets
  `{"type":"detections","seq":…,"error":"…"}`.

## Backpressure and loss
- The server keeps only the newest undecoded frame; older ones are dropped and counted.
- No frame for 1.5 s makes the source yield "no frame"; the pipeline declares the camera lost
  after 2 s and the engine falls back to voice (see `docs/engine_rules.md`).
- One browser camera is active at a time; a new connection replaces the previous one's rate
  callback.

## Privacy
Frames are processed in memory and never written to disk unless session recording is enabled
(the same rule as microphone audio, `docs/voice_privacy.md`).
