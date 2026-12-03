import { useEffect, useRef, useState } from "react";
import { useNavigate, useParams, useSearchParams } from "react-router-dom";
import { api, errorMessage } from "../../api/client";
import { audioContext, unlockAudio } from "../../audio/context";
import { DEVICE_HELP, useMedia, type DeviceStatus } from "../../state/media";
import { Button, IconButton } from "../../ui/controls";
import { Icon, type IconName } from "../../ui/Icon";
import { TopBar } from "../../ui/TopBar";

interface ServerCheck {
  scale: { ok: boolean; simulated: boolean; detail: string; ports?: string[] };
  tags: { ingredient: string; marker_id: number | null; mapped: boolean }[];
  tags_ok: boolean;
  tags_detail: string;
}

type Mode = "real" | "manual" | "simulated";

/** ``?vision=`` (or the older ``?mode=sim``) picks the mode; the default is the real camera. */
export function initialMode(params: URLSearchParams): Mode {
  const v = params.get("vision");
  if (v === "real" || v === "manual" || v === "simulated") return v;
  return params.get("mode") === "sim" ? "simulated" : "real";
}

/** Live input level of a microphone stream (dBFS-ish, 0 = loud). */
export function useLevel(stream: MediaStream | null): number {
  const [level, setLevel] = useState(-90);
  useEffect(() => {
    if (!stream || typeof AudioContext === "undefined") return;
    const ctx = audioContext();
    const an = ctx.createAnalyser();
    an.fftSize = 1024;
    const src = ctx.createMediaStreamSource(stream);
    src.connect(an);
    const buf = new Float32Array(an.fftSize);
    let raf = 0;
    const tick = () => {
      an.getFloatTimeDomainData(buf);
      let sum = 0;
      for (const v of buf) sum += v * v;
      setLevel(Math.max(-90, 20 * Math.log10(Math.sqrt(sum / buf.length) + 1e-9)));
      raf = requestAnimationFrame(tick);
    };
    tick();
    return () => {
      cancelAnimationFrame(raf);
      src.disconnect();
    };
  }, [stream]);
  return level;
}

function Check({ icon, title, status, detail, children }: {
  icon: IconName; title: string; status: "ok" | "warn" | "fail" | "wait"; detail?: string; children?: React.ReactNode;
}) {
  const label = { ok: "Ready", warn: "Check", fail: "Not available", wait: "Checking…" }[status];
  return (
    <section className="card check-card" aria-labelledby={`chk-${icon}`}>
      <div className="row">
        <Icon name={icon} />
        <h2 id={`chk-${icon}`} className="grow">{title}</h2>
        <span className={`badge ${status === "ok" ? "ok" : status === "wait" ? "" : status === "warn" ? "warn" : "danger"}`}>
          <Icon name={status === "ok" ? "check" : status === "wait" ? "sync" : "alert"} size={16} /> {label}
        </span>
      </div>
      {detail && <p className={status === "ok" ? "muted" : ""}>{detail}</p>}
      {children}
    </section>
  );
}

function deviceStatus(s: DeviceStatus): "ok" | "fail" | "wait" {
  return s === "ok" ? "ok" : s === "asking" || s === "idle" ? "wait" : "fail";
}

/** Camera, microphone, scale and tags before cooking; continue with reduced capabilities if needed. */
export function Setup() {
  const { id = "" } = useParams();
  const [params] = useSearchParams();
  const nav = useNavigate();
  const media = useMedia();
  const [mode, setMode] = useState<Mode>(() => initialMode(params));
  const [server, setServer] = useState<ServerCheck | null>(null);
  const [tare, setTare] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const video = useRef<HTMLVideoElement>(null);
  const level = useLevel(media.mic);

  useEffect(() => {
    void media.openCamera();
    void media.openMic();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (video.current && media.camera) video.current.srcObject = media.camera;
  }, [media.camera]);

  async function runServerCheck(m: Mode) {
    setServer(null);
    const { data } = await api.GET("/api/setup/check", { params: { query: { recipe_id: id, mode: m === "simulated" ? "sim" : "hardware" } } });
    setServer((data as unknown as ServerCheck) ?? null);
  }
  useEffect(() => {
    void runServerCheck(mode);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mode, id]);

  async function doTare() {
    setTare("Zeroing…");
    const { data, error: err } = await api.POST("/api/scale/command", { body: { command: "tare", sim: mode === "simulated" || !!server?.scale.simulated, grams: null } });
    setTare(data ? data.message : errorMessage(err, "Couldn't reach the scale."));
  }

  const scaleOk = !!server?.scale.ok;
  const camOk = media.cameraStatus === "ok";
  const micOk = media.micStatus === "ok";
  const reduced = [
    !scaleOk && "No scale: you'll confirm amounts by voice or with the Next button.",
    !camOk && (mode === "simulated"
      ? "No camera: no video is recorded (the simulated detections still run)."
      : "No camera: say which container you're using, and say done when mixing is finished. No video is recorded."),
    !micOk && "No microphone: use the on-screen buttons (Next, Repeat, Pause). Instructions are still spoken and shown.",
  ].filter(Boolean) as string[];

  async function start() {
    void unlockAudio(); // inside the click: lets the assistant speak and hear on every browser
    setBusy(true);
    setError("");
    const autopilot = (params.get("autopilot") as "off" | "hands" | "full" | null) ?? "hands";
    const speed = Number(params.get("speed") ?? 1);
    const { data, error: err } = await api.POST("/api/sessions", {
      body: {
        recipe_id: id, vision: mode, scale_source: "auto", scale: scaleOk, camera: camOk || mode === "simulated", voice: micOk,
        autopilot: mode === "simulated" ? autopilot : "off", speed: mode === "simulated" && Number.isFinite(speed) ? speed : 1,
        // Timers run in real time unless a simulated session explicitly asks (?fast=1).
        fast_timers: mode === "simulated" && params.get("fast") === "1",
        // "Read me the recipe" asks for the read-out; otherwise the user's setting decides.
        readout: (params.get("readout") as "on" | "off" | "ask" | null) ?? undefined,
      },
    });
    setBusy(false);
    if (!data) {
      setError(errorMessage(err, "Couldn't start the session."));
      return;
    }
    nav(`/record/live/${data.id}`);
  }

  return (
    <>
      <TopBar left={<IconButton icon="back" label="Back to overview" onClick={() => nav(`/record/overview/${id}`)} />} />
      <main id="main" className="page setup stack">
        <div className="row wrap">
          <h1 className="grow">Setup check</h1>
          <div role="radiogroup" aria-label="Camera mode" className="row seg">
            {([["real", "Real camera"], ["manual", "Manual"], ["simulated", "Simulated"]] as [Mode, string][]).map(([m, label]) => (
              <label key={m} className={`seg-opt${mode === m ? " on" : ""}`}>
                <input type="radio" name="mode" checked={mode === m} onChange={() => setMode(m)} /> {label}
              </label>
            ))}
          </div>
        </div>
        <p className={`notice${mode === "simulated" ? " warn" : ""}`}>
          {mode === "real" && "Real camera: ingredients are recognized only from their printed tags, seen by this camera. Nothing is confirmed without a tag in view."}
          {mode === "manual" && "Manual: tags are still read by the camera, and you can also confirm an ingredient yourself (a button, or say \u201cthis is sugar\u201d). Manual confirmations are logged as manual."}
          {mode === "simulated" && "SIMULATED: a simulator plays the kitchen (containers and scale). Your camera is not used for detection. Everything is labelled SIMULATED."}
        </p>

        <div className="setup-grid">
          <Check icon="camera" title="Camera" status={deviceStatus(media.cameraStatus)}
            detail={camOk ? "Point it at the bowl and the counter." : DEVICE_HELP.camera[media.cameraStatus]}>
            <div className="preview">
              {camOk ? <video ref={video} autoPlay muted playsInline aria-label="Camera preview" /> : <span className="muted">No preview</span>}
            </div>
            {!camOk && <Button onClick={() => void media.openCamera()}>Check again</Button>}
          </Check>

          <Check icon="mic" title="Microphone" status={deviceStatus(media.micStatus)}
            detail={micOk ? "Say something: the bar should move." : DEVICE_HELP.mic[media.micStatus]}>
            {micOk && (
              <div className="meter" role="meter" aria-label="Microphone level" aria-valuemin={-90} aria-valuemax={0} aria-valuenow={Math.round(level)}>
                <span style={{ width: `${Math.max(0, Math.min(100, ((level + 70) / 70) * 100))}%` }} />
              </div>
            )}
            {!micOk && <Button onClick={() => void media.openMic()}>Check again</Button>}
            <a className="small" href="/audio-check">Full audio check</a>
          </Check>

          <Check icon="scale" title="Scale" status={server ? (scaleOk ? "ok" : "fail") : "wait"} detail={server?.scale.detail}>
            {server && (
              <div className="row wrap">
                <Button onClick={() => void doTare()} disabled={!scaleOk}>Tare (empty platform)</Button>
                {mode !== "simulated" && <Button onClick={() => void runServerCheck(mode)}>Check again</Button>}
              </div>
            )}
            {tare && <p role="status">{tare}</p>}
            <p className="muted small">Each step measures the change in weight, so the bowl can stay on.</p>
          </Check>

          <Check icon="tag" title="Container tags" status={server ? (server.tags_ok ? "ok" : "warn") : "wait"}
            detail={server ? (server.tags.length === 0 ? "This recipe doesn't use tagged containers." : server.tags_ok ? "All containers have tags." : server.tags_detail) : undefined}>
            {server && server.tags.length > 0 && (
              <ul className="tag-list">
                {server.tags.map((t) => (
                  <li key={t.ingredient}>
                    <Icon name={t.mapped ? "check" : "alert"} size={18} /> {t.ingredient}
                    <span className="muted"> · marker {t.marker_id ?? "not set"}</span>
                  </li>
                ))}
              </ul>
            )}
          </Check>
        </div>

        {reduced.length > 0 && server && (
          <div className="notice warn" role="note">
            <strong>Reduced capabilities</strong>
            <ul>{reduced.map((r) => <li key={r}>{r}</li>)}</ul>
          </div>
        )}
        {error && <p className="notice danger" role="alert">{error}</p>}
        <div className="row actions bottom-actions">
          <Button onClick={() => nav(`/record/overview/${id}`)}>Back</Button>
          <Button variant="primary" big onClick={() => void start()} disabled={busy || !server}>
            {reduced.length ? "Continue with reduced capabilities" : "Start cooking"}
          </Button>
        </div>
      </main>
    </>
  );
}
