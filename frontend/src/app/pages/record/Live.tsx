import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { api } from "../../api/client";
import { CookSocket, type CookStatus, type Detection, type Snapshot, type TimerLine } from "../../live/cookSocket";
import { audioRunning, onAudioState, unlockAudio } from "../../audio/context";
import { LiveVoice, type VoiceState } from "../../live/voice";
import { formatWeight } from "../../format";
import { useMedia } from "../../state/media";
import { useSettings } from "../../state/settings";
import { Button } from "../../ui/controls";
import { Captions } from "../../ui/feedback";
import { Icon } from "../../ui/Icon";

export function mmss(s: number): string {
  const t = Math.max(0, Math.ceil(s));
  return `${Math.floor(t / 60)}:${String(t % 60).padStart(2, "0")}`;
}

function CameraView({ detections, simulated }: { detections: Detection[]; simulated: boolean }) {
  const camera = useMedia((s) => s.camera);
  const ref = useRef<HTMLVideoElement>(null);
  useEffect(() => {
    if (ref.current && camera) ref.current.srcObject = camera;
  }, [camera]);
  return (
    <div className="camera-view">
      {camera ? <video ref={ref} autoPlay muted playsInline aria-label="Camera" /> : <div className="camera-off muted"><Icon name="camera" size={40} /><span>Camera off</span></div>}
      <div className="boxes" aria-live="polite">
        {detections.map((d, k) => (
          <div key={`${d.tag}-${k}`} className={`box${d.presented ? " presented" : ""}`}
            style={{ left: `${d.box[0] * 100}%`, top: `${d.box[1] * 100}%`, width: `${d.box[2] * 100}%`, height: `${d.box[3] * 100}%` }}>
            <span className="box-label">{d.label}{d.presented ? " ✓" : ""}</span>
          </div>
        ))}
      </div>
      {simulated && <span className="sim-badge">Simulated sensors</span>}
    </div>
  );
}

function WeightReadout({ s }: { s: Snapshot }) {
  const { net, target, connected } = s.weight;
  const units = useSettings((x) => x.settings.units);
  const w = (g: number | null | undefined) => (g != null ? formatWeight(g, units) : "—");
  if (!s.capabilities.scale) return <p className="weight muted">No scale: confirm amounts by voice or with Next.</p>;
  if (connected === false) return <p className="weight notice warn" role="status">Scale disconnected. Check the cable.</p>;
  const pct = target && net != null ? Math.max(0, Math.min(100, (net / target) * 100)) : 0;
  return (
    <div className="weight">
      <div className="weight-nums">
        <div><span className="muted">On the scale</span><strong>{w(net)}</strong></div>
        <div><span className="muted">Target</span><strong>{w(target || null)}</strong></div>
        <div><span className="muted">Left to add</span><strong>{w(s.left_to_add)}</strong></div>
      </div>
      {target ? (
        <div className="bar" role="progressbar" aria-label="Amount added" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(pct)}>
          <span style={{ width: `${pct}%` }} />
        </div>
      ) : null}
    </div>
  );
}

function TimerStrip({ timers }: { timers: TimerLine[] }) {
  if (!timers.length) return null;
  return (
    <ul className="timer-strip" aria-label="Timers">
      {timers.map((t) => (
        <li key={t.id} className={t.remaining_s <= 0 ? "done" : ""}>
          <Icon name="timer" size={20} /> <span>{t.label}</span> <strong>{t.remaining_s <= 0 ? "Done" : mmss(t.remaining_s)}</strong>
        </li>
      ))}
    </ul>
  );
}

export interface LiveSlots {
  /** Recording controls (F5): rendered in the header; called with the session id. */
  recorder?: (sessionId: string, snapshot: Snapshot | null) => ReactNode;
}

/** The live cooking screen: camera with detections, weight, step card, progress, timers, transcript. */
export function Live({ slots, makeSocket }: { slots?: LiveSlots; makeSocket?: (url: string) => WebSocket }) {
  const { sid = "" } = useParams();
  const nav = useNavigate();
  const [snap, setSnap] = useState<Snapshot | null>(null);
  const [status, setStatus] = useState<CookStatus>("connecting");
  const [voice, setVoice] = useState<{ state: VoiceState; detail?: string }>({ state: "off" });
  const [soundOn, setSoundOn] = useState(audioRunning());
  useEffect(() => onAudioState(setSoundOn), []);
  const sock = useRef<CookSocket | null>(null);
  const voiceRef = useRef<LiveVoice | null>(null);
  const [ending, setEnding] = useState(false);

  useEffect(() => {
    const s = new CookSocket(sid, setSnap, setStatus, makeSocket);
    sock.current = s;
    s.connect();
    return () => s.close();
  }, [sid, makeSocket]);

  const wantsVoice = !!snap?.capabilities.voice && !snap.ended;
  useEffect(() => {
    if (!wantsVoice || voiceRef.current) return;
    const v = new LiveVoice(sid, (state, detail) => setVoice({ state, detail }));
    voiceRef.current = v;
    void v.start();
  }, [wantsVoice, sid]);
  useEffect(() => () => voiceRef.current?.stop(), []);
  useEffect(() => {
    if (snap?.ended) voiceRef.current?.stop();
  }, [snap?.ended]);

  const send = useCallback((text: string) => {
    if (!sock.current?.command(text)) {
      void api.POST("/api/sessions/{sid}/command", { params: { path: { sid } }, body: { text } });
    }
  }, [sid]);

  const paused = !!snap?.paused;
  const togglePause = useCallback(() => send(paused ? "resume" : "pause"), [send, paused]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const el = e.target as HTMLElement;
      if (el.closest("input, textarea, select, [contenteditable=true]") || e.metaKey || e.ctrlKey || e.altKey) return;
      if (e.key === " " && !el.closest("button, a")) {
        e.preventDefault();
        togglePause();
      } else if (e.key.toLowerCase() === "n") send("next");
      else if (e.key.toLowerCase() === "r") send("repeat");
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [send, togglePause]);

  async function finish() {
    setEnding(true);
    await api.POST("/api/sessions/{sid}/end", { params: { path: { sid } } });
    voiceRef.current?.stop();
    sock.current?.close();
    nav(`/review/${sid}`);
  }

  if (status === "not_found") {
    return <main id="main" className="page"><h1>Session not found</h1><p className="muted">It may have ended. Recordings are on Home.</p><Button onClick={() => nav("/")}>Home</Button></main>;
  }

  const current = snap?.steps.find((x) => x.state === "current");
  const stepNo = snap?.engine.step ?? 0;
  const total = snap?.engine.steps ?? snap?.steps.length ?? 0;
  const hint = snap?.engine.weight_phase ? "Pour onto the scale" : snap?.engine.mix_phase ? "Mixing" : "";

  return (
    <div className="live">
      <header className="live-head row">
        <span className={`badge ${status === "open" ? "ok" : "warn"}`} role="status">
          {status === "open" ? "Connected" : status === "reconnecting" ? "Reconnecting…" : "Connecting…"}
        </span>
        <span className={`badge ${voice.state === "listening" ? "ok" : voice.state === "error" ? "danger" : ""}`} title={voice.detail}>
          <Icon name="mic" size={16} /> {voice.state === "listening" ? "Listening" : voice.state === "starting" ? "Starting mic…" : voice.state === "error" ? "Mic problem" : "Mic off"}
        </span>
        <span className="grow" />
        {slots?.recorder?.(sid, snap)}
        <Button onClick={() => (snap?.ended || confirm("End this session now?")) && void finish()} disabled={ending}>
          {snap?.ended ? "Finish" : "End session"}
        </Button>
      </header>
      {wantsVoice && !soundOn && (
        <div className="notice warn row wrap live-notice" role="alert">
          <span className="grow">Sound is off in this tab, so the assistant can't speak or hear you. Browsers only turn it on after a tap.</span>
          <Button variant="primary" icon="play" onClick={() => void unlockAudio()}>Tap to turn on sound</Button>
        </div>
      )}
      {voice.state === "error" && voice.detail && (
        <div className="notice danger row wrap live-notice" role="alert">
          <span className="grow">{voice.detail} The on-screen buttons still work.</span>
          <a className="btn" href="/audio-check">Run the audio check</a>
        </div>
      )}

      <main id="main" className="live-grid">
        <h1 className="visually-hidden">Cooking</h1>
        <section className="live-left" aria-label="Camera and scale">
          <CameraView detections={snap?.detections ?? []} simulated={!!snap?.simulated} />
          {snap && <WeightReadout s={snap} />}
          <section className="card transcript" aria-labelledby="tr-h">
            <h2 id="tr-h">Conversation</h2>
            <Captions lines={snap?.captions ?? []} max={4} />
          </section>
        </section>

        <section className="live-right" aria-label="Steps">
          {snap?.ended ? (
            <div className="card step-card done" role="status">
              <p className="step-no">All done</p>
              <p className="step-text">{snap.end_reason === "completed" || !snap.end_reason ? "Nice work. Review the session to see your notes." : `Session ended: ${snap.end_reason}.`}</p>
              <Button variant="primary" big onClick={() => void finish()} disabled={ending}>Review the session</Button>
            </div>
          ) : (
            <div className={`card step-card${paused ? " paused" : ""}`} aria-live="polite">
              <p className="step-no">Step {stepNo} of {total}{paused ? " · Paused" : ""}</p>
              <p className="step-text">{snap?.engine.step_text ?? current?.text ?? "Starting…"}</p>
              {hint && <p className="muted">{hint}</p>}
            </div>
          )}
          <TimerStrip timers={snap?.timers ?? []} />
          <div className="controls" role="group" aria-label="Session controls">
            <Button big icon={paused ? "play" : "pause"} onClick={togglePause} disabled={!snap || snap.ended} aria-keyshortcuts="Space">
              {paused ? "Resume" : "Pause"}
            </Button>
            <Button big icon="repeat" onClick={() => send("repeat")} disabled={!snap || snap.ended} aria-keyshortcuts="R">Repeat</Button>
            <Button big variant="primary" icon="next" onClick={() => send("next")} disabled={!snap || snap.ended} aria-keyshortcuts="N">Next</Button>
          </div>
          <ol className="progress-list" aria-label="Progress">
            {(snap?.steps ?? []).map((st) => (
              <li key={st.order} className={st.state} aria-current={st.state === "current" ? "step" : undefined}>
                <span className="dot" aria-hidden="true">{st.state === "done" ? <Icon name="check" size={16} /> : st.order}</span>
                <span>{st.text}</span>
                {st.state === "done" && <span className="visually-hidden"> (done)</span>}
              </li>
            ))}
          </ol>
        </section>
      </main>
    </div>
  );
}
