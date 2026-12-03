import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import type { CameraDetections, CameraServerMessage } from "../../../camera/protocol";
import { useCameraSocket } from "../../live/useCameraUplink";
import { DEVICE_HELP, useMedia } from "../../state/media";
import { Button, IconButton } from "../../ui/controls";
import { Icon } from "../../ui/Icon";
import { TopBar } from "../../ui/TopBar";

/** No answer from the server for this long while streaming: say so instead of a stale view. */
const STALE_MS = 2500;

/** What the page should say about the latest analysis. Pure, for tests. */
export function describe(d: CameraDetections | null, stale: boolean): { status: string; warnings: string[] } {
  if (!d || stale) return { status: "Waiting for video…", warnings: [] };
  if (d.error) return { status: `Couldn't read that frame: ${d.error}`, warnings: [] };
  const markers = d.markers ?? [];
  const warnings: string[] = [];
  if (d.quality?.glare) warnings.push("Glare: a bright reflection is on the picture. Tilt the container or move the light.");
  if (d.quality?.dark) warnings.push("Too dark: turn on a light.");
  if (markers.length === 0) return { status: "Nothing detected", warnings };
  const names = markers.map((m) => `#${m.id} ${m.ingredient ?? "(not registered)"}`);
  return { status: `Detected: ${names.join(", ")}`, warnings };
}

/** Live camera → server tag detector, with outlines, frame rate and lighting. Confirms nothing. */
export function CameraTest() {
  const nav = useNavigate();
  const media = useMedia();
  const video = useRef<HTMLVideoElement>(null);
  const [last, setLast] = useState<CameraDetections | null>(null);
  const [lastAt, setLastAt] = useState(0);
  const [now, setNow] = useState(() => Date.now());

  useEffect(() => {
    if (!media.camera) void media.openCamera();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  useEffect(() => {
    if (video.current && media.camera) video.current.srcObject = media.camera;
  }, [media.camera]);
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 500);
    return () => clearInterval(t);
  }, []);

  const state = useCameraSocket("?purpose=test", media.camera, true, (m: CameraServerMessage) => {
    if (m.type === "detections") {
      setLast(m);
      setLastAt(Date.now());
    }
  }, 640);
  const stale = state !== "streaming" || now - lastAt > STALE_MS;
  const { status, warnings } = describe(last, stale);
  const size = last?.frame_size;
  const markers = stale ? [] : last?.markers ?? [];

  return (
    <>
      <TopBar left={<IconButton icon="back" label="Back" onClick={() => nav(-1)} />} />
      <main id="main" className="page stack camera-test">
        <h1>Camera test</h1>
        <p className="muted">Hold a tagged container up to the camera. Each tag found gets an outline with its number and ingredient. Nothing here is confirmed or added to a recipe.</p>
        <div className="camera-view">
          {media.camera
            ? <video ref={video} autoPlay muted playsInline aria-label="Camera" />
            : <div className="camera-off muted"><Icon name="camera" size={40} /><span>{DEVICE_HELP.camera[media.cameraStatus]}</span></div>}
          {size && markers.length > 0 && (
            <svg className="tag-overlay" viewBox={`0 0 ${size[0]} ${size[1]}`} preserveAspectRatio="xMidYMid meet" aria-hidden="true">
              {markers.map((m, k) => {
                const [lx, ly] = m.corners[0] ?? [0, 0];
                return (
                  <g key={`${m.id}-${k}`} className={m.ingredient ? "tag presented" : "tag"}>
                    <polygon points={m.corners.map(([x, y]) => `${x},${y}`).join(" ")} />
                    <text x={lx} y={Math.max(14, ly - 8)}>#{m.id} {m.ingredient ?? "not registered"}</text>
                  </g>
                );
              })}
            </svg>
          )}
        </div>
        {!media.camera && <Button onClick={() => void media.openCamera()}>Try the camera again</Button>}
        <section className="card stack" aria-labelledby="ct-status">
          <h2 id="ct-status" role="status" aria-live="polite">{status}</h2>
          {warnings.map((w) => <p key={w} className="notice warn small">{w}</p>)}
          {markers.some((m) => !m.ingredient) && (
            <p className="notice small">A tag that isn't registered is ignored while cooking. Register it in Settings → Containers.</p>
          )}
          <dl className="stats">
            <div><dt>Connection</dt><dd>{{ off: "Off", connecting: "Connecting…", streaming: "Streaming", error: "Failed" }[state]}</dd></div>
            <div><dt>Frames analysed</dt><dd>{stale ? "–" : `${(last?.fps ?? 0).toFixed(1)} fps`}</dd></div>
            <div><dt>Brightness</dt><dd>{stale || !last?.quality ? "–" : `${Math.round(last.quality.brightness)} / 255`}</dd></div>
            <div><dt>Glare</dt><dd>{stale || !last?.quality ? "–" : `${(last.quality.glare_fraction * 100).toFixed(1)}% of the picture`}</dd></div>
          </dl>
        </section>
      </main>
    </>
  );
}
