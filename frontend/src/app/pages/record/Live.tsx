import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { api } from "../../api/client";
import { CookSocket, type CookStatus, type Snapshot, type StepTimer, type TimerLine } from "../../live/cookSocket";
import { playChime } from "../../audio/chime";
import { audioRunning, onAudioState, unlockAudio } from "../../audio/context";
import { LiveVoice, type VoiceState } from "../../live/voice";
import { formatWeight, sentence } from "../../format";
import { useCameraUplink } from "../../live/useCameraUplink";
import { useMedia } from "../../state/media";
import { useSettings } from "../../state/settings";
import { Button } from "../../ui/controls";
import { Captions } from "../../ui/feedback";
import { Icon } from "../../ui/Icon";

export function mmss(s: number): string {
  const t = Math.max(0, Math.ceil(s));
  return `${Math.floor(t / 60)}:${String(t % 60).padStart(2, "0")}`;
}

function CameraView({ snap }: { snap: Snapshot | null }) {
  const camera = useMedia((s) => s.camera);
  const ref = useRef<HTMLVideoElement>(null);
  useEffect(() => {
    if (ref.current && camera) ref.current.srcObject = camera;
  }, [camera]);
  const detections = snap?.detections ?? [];
  const simulatedCam = !!snap?.camera_simulated;
  const size = snap?.camera?.frame_size;
  const real = detections.filter((d) => d.corners && d.corners.length === 4);
  const boxes = detections.filter((d) => d.box);
  return (
    <div className="camera-view">
      {camera ? <video ref={ref} autoPlay muted playsInline aria-label="Camera" /> : <div className="camera-off muted"><Icon name="camera" size={40} /><span>Camera off</span></div>}
      {size && real.length > 0 && (
        <svg className="tag-overlay" viewBox={`0 0 ${size[0]} ${size[1]}`} preserveAspectRatio="xMidYMid meet" aria-hidden="true">
          {real.map((d, k) => {
            const pts = d.corners!.map(([x, y]) => `${x},${y}`).join(" ");
            const [lx, ly] = d.corners![0]!;
            return (
              <g key={`${d.tag}-${k}`} className={d.presented ? "tag presented" : "tag"}>
                <polygon points={pts} />
                <text x={lx} y={Math.max(14, ly - 8)}>#{d.tag} {d.label}</text>
              </g>
            );
          })}
        </svg>
      )}
      <div className="boxes" aria-live="polite">
        {boxes.map((d, k) => (
          <div key={`${d.tag}-${k}`} className={`box${d.presented ? " presented" : ""}`}
            style={{ left: `${d.box![0] * 100}%`, top: `${d.box![1] * 100}%`, width: `${d.box![2] * 100}%`, height: `${d.box![3] * 100}%` }}>
            <span className="box-label">{d.label}{d.presented ? " ✓" : ""}</span>
          </div>
        ))}
      </div>
      {simulatedCam && <span className="sim-badge">SIMULATED camera</span>}
    </div>
  );
}

/** What the camera is looking for, and only what has positive evidence. */
function VisionPanel({ snap, onConfirm, uplink }: { snap: Snapshot; onConfirm: () => void; uplink: string }) {
  const exp = snap.expected;
  const det = snap.detection;
  const cam = snap.camera;
  const simulated = !!snap.camera_simulated;
  const notReceiving = !simulated && cam && !cam.receiving;
  const q = cam?.quality;
  if (!exp || !det || det.state === "idle") {
    return notReceiving ? <p className="notice warn" role="status"><Icon name="camera" /> Camera not receiving video{uplink === "error" ? " (the stream was refused; reload the page)" : ""}.</p> : null;
  }
  const name = exp.ingredient;
  return (
    <section className="card vision-panel" aria-labelledby="vision-h" aria-live="polite">
      {det.state === "confirmed" ? (
        <p id="vision-h" className="detected"><Icon name="check" /> {sentence(name)} detected ✓</p>
      ) : (
        <>
          <h2 id="vision-h">Looking for: {name}</h2>
          <p>{exp.marker_id === null ? `The ${name} has no tag. Confirm it yourself when you're holding it.` : `Show the ${name} container to the camera.`}</p>
          {det.state === "candidate" && det.candidate && (
            <div className="bar" role="progressbar" aria-label={`Recognizing the ${name} tag`} aria-valuemin={0} aria-valuemax={det.candidate.needed} aria-valuenow={Math.min(det.candidate.frames, det.candidate.needed)}>
              <span style={{ width: `${Math.min(100, (det.candidate.frames / det.candidate.needed) * 100)}%` }} />
            </div>
          )}
          {det.state === "wrong" && det.wrong && <p className="notice warn">That's the {det.wrong.ingredient}. This step needs the {name}.</p>}
          {det.unregistered.length > 0 && (
            <p className="muted small">Tag {det.unregistered.map((i) => `#${i}`).join(", ")} isn't assigned to an ingredient (Settings → Containers).</p>
          )}
          {notReceiving && <p className="notice warn" role="status"><Icon name="camera" /> Camera not receiving video.{snap.manual_allowed ? "" : " Waiting; manual confirmation is offered after 20 seconds."}</p>}
          {!notReceiving && !simulated && q && (q.glare || q.dark) && (
            <p className="notice warn small">{q.glare ? "Glare on the picture: tilt the container or move it out of the reflection." : "Too dark: turn on a light."}</p>
          )}
          {snap.manual_allowed && (
            <Button onClick={onConfirm}>Confirm {name} manually</Button>
          )}
        </>
      )}
    </section>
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

/** Oven timers, timers you set, and the bake. ``age_s``: seconds since the snapshot arrived, so a
 * running timer keeps counting between snapshots (and after a hidden tab, until the re-sync). */
export function TimerStrip({ timers, age_s = 0 }: { timers: TimerLine[]; age_s?: number }) {
  const shown = timers.filter((t) => !t.step || t.background); // a step's own timer has its own panel
  if (!shown.length) return null;
  return (
    <ul className="timer-strip" aria-label="Timers">
      {shown.map((t) => {
        const running = !t.paused && t.state !== "not_started";
        const left = Math.max(0, t.remaining_s - (running ? age_s : 0));
        const text = t.state === "not_started" ? "Not started" : left <= 0 ? "Done" : `${mmss(left)}${t.paused ? " paused" : ""}`;
        return (
          <li key={t.id} className={left <= 0 && running ? "done" : t.paused || t.state === "not_started" ? "muted" : ""}>
            <Icon name="timer" size={20} /> <span>{t.label}</span> <strong>{text}</strong>
          </li>
        );
      })}
    </ul>
  );
}

/** The current step's timer: Start / Pause / Resume (the same words you can say). */
export function StepTimerPanel({ timer, send, disabled }: { timer: StepTimer; send: (text: string) => void; disabled?: boolean }) {
  const left = timer.remaining_s ?? timer.seconds;
  const badge = { ready: "Not started", running: "Running", paused: "Paused", done: "Time's up" }[timer.phase];
  if (timer.background) {
    // The bake: its time is in the timer strip next to the oven; here only the controls.
    return (
      <section className={`card step-timer bake ${timer.phase}`} aria-labelledby="st-h">
        <div className="row">
          <Icon name="timer" />
          <h2 id="st-h" className="grow">{timer.label}</h2>
          <span className={`badge${timer.phase === "paused" ? " warn" : timer.phase === "running" ? " ok" : ""}`} role="status">{badge}</span>
        </div>
        {timer.range && <p className="muted">{timer.range}</p>}
        <div className="row wrap">
          {timer.phase === "ready" && <Button big variant="primary" icon="play" onClick={() => send("start")} disabled={disabled}>Start</Button>}
          {timer.phase === "running" && <Button big icon="pause" onClick={() => send("wait")} disabled={disabled}>Pause</Button>}
          {timer.phase === "paused" && <Button big variant="primary" icon="play" onClick={() => send("resume")} disabled={disabled}>Resume</Button>}
        </div>
        <p className="muted small">
          {timer.phase === "ready" ? "Put the tray in, then press Start or say \u201cstart\u201d." : timer.phase === "done" ? "Take the tray out, then say \u201cdone\u201d." : "The time is shown with the oven timer above."}
        </p>
      </section>
    );
  }
  return (
    <section className={`card step-timer ${timer.phase}`} aria-labelledby="st-h">
      <div className="row">
        <Icon name="timer" />
        <h2 id="st-h" className="grow">{timer.label}</h2>
        <span className={`badge${timer.phase === "paused" ? " warn" : timer.phase === "running" ? " ok" : ""}`} role="status">{badge}</span>
      </div>
      <p className="step-timer-time" aria-label={`${mmss(left)} left`}>{timer.phase === "done" ? "0:00" : mmss(left)}</p>
      {timer.range && <p className="muted">{timer.checked ? `${timer.range}: checking again at the end of the range` : timer.range}</p>}
      <div className="row wrap">
        {timer.phase === "ready" && <Button big variant="primary" icon="play" onClick={() => send("start")} disabled={disabled}>Start</Button>}
        {timer.phase === "running" && <Button big icon="pause" onClick={() => send("wait")} disabled={disabled}>Pause</Button>}
        {timer.phase === "paused" && <Button big variant="primary" icon="play" onClick={() => send("resume")} disabled={disabled}>Resume</Button>}
      </div>
      <p className="muted small">
        {timer.phase === "ready" ? "Or say \u201cstart\u201d." : timer.phase === "running" ? "Say \u201cwait\u201d to pause it." : timer.phase === "paused" ? "Say \u201cresume\u201d to carry on." : ""}
      </p>
    </section>
  );
}

/** A hidden tab or a locked screen: re-sync with the server on return (it keeps every timer),
 * count running timers on between snapshots, and say so if the bake ended while away. */
export function useAwayTimers(snap: Snapshot | null, resync: () => void) {
  const [missed, setMissed] = useState(false);
  const [receivedAt, setReceivedAt] = useState(() => Date.now());
  const [now, setNow] = useState(() => Date.now());
  const away = useRef(false);
  const lastPhase = useRef<string | undefined>(undefined);
  useEffect(() => setReceivedAt(Date.now()), [snap]);
  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(id);
  }, []);
  useEffect(() => {
    const onVis = () => {
      if (document.visibilityState === "hidden") away.current = true;
      else {
        setNow(Date.now());
        resync();
      }
    };
    document.addEventListener("visibilitychange", onVis);
    return () => document.removeEventListener("visibilitychange", onVis);
  }, [resync]);
  useEffect(() => {
    const st = snap?.step_timer;
    const phase = st?.background ? st.phase : undefined;
    if (phase === "done" && lastPhase.current && lastPhase.current !== "done" && away.current) setMissed(true);
    if (!st?.background) setMissed(false);
    lastPhase.current = phase;
    if (document.visibilityState === "visible") away.current = false;
  }, [snap]);
  // Only real time is counted on locally; simulated time comes from the server alone.
  const realTime = snap?.time_scale?.real_time !== false;
  return { missed, dismiss: () => setMissed(false), age_s: realTime ? Math.max(0, (now - receivedAt) / 1000) : 0 };
}

export interface LiveSlots {
  /** Recording controls (F5): rendered in the header; called with the session id. */
  recorder?: (sessionId: string, snapshot: Snapshot | null) => ReactNode;
}

/** The live cooking screen: camera with detections, weight, step card, progress, timers, transcript. */
/** The recipe read-out before step 1: the spoken text in large type, Skip and Read again. */
export function BriefingCard({ briefing, send }: { briefing: { text: string | null; asked: boolean }; send: (text: string) => void }) {
  if (briefing.asked) {
    return (
      <div className="card step-card" aria-live="polite">
        <p className="step-no">Before you start</p>
        <p className="step-text">Do you want me to read the recipe first?</p>
        <div className="row wrap">
          <Button big onClick={() => send("yes")}>Yes, read it</Button>
          <Button big variant="primary" onClick={() => send("no")}>No, start cooking</Button>
        </div>
      </div>
    );
  }
  return (
    <div className="card step-card" aria-live="polite">
      <p className="step-no">The plan</p>
      <p className="briefing-text">{briefing.text ?? "Reading the recipe…"}</p>
      <div className="row wrap">
        <Button big icon="repeat" onClick={() => send("read it again")}>Read me the recipe</Button>
        <Button big variant="primary" icon="next" onClick={() => send("skip")}>Skip, start cooking</Button>
      </div>
    </div>
  );
}

export function Live({ slots, makeSocket }: { slots?: LiveSlots; makeSocket?: (url: string) => WebSocket }) {
  const { sid = "" } = useParams();
  const nav = useNavigate();
  const [snap, setSnap] = useState<Snapshot | null>(null);
  const cameraStream = useMedia((m) => m.camera);
  const realVision = !!snap && snap.vision_mode !== undefined && snap.vision_mode !== "simulated";
  const uplink = useCameraUplink(sid, cameraStream, realVision && !snap?.ended);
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

  const resync = useCallback(() => sock.current?.resync(), []);
  const awayTimers = useAwayTimers(snap, resync);
  const paused = !!snap?.paused || snap?.step_timer?.phase === "paused";
  const chimes = snap ? snap.chimes ?? 0 : null;
  const heardChimes = useRef<number | null>(null);
  useEffect(() => {
    if (chimes === null) return;
    // The first snapshot sets the baseline: a chime from before this screen opened stays silent.
    if (heardChimes.current !== null && chimes > heardChimes.current) playChime();
    heardChimes.current = chimes;
  }, [chimes]);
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
  const wp = snap?.engine.weight_phase;
  const hint = wp === "pouring" || wp === "overshoot" ? "Pour onto the scale" : snap?.engine.mix_phase ? "Mixing" : "";
  const simParts = [snap?.camera_simulated && "camera", snap?.scale_simulated && "scale"].filter(Boolean) as string[];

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
      {simParts.length > 0 && (
        <div className="sim-banner" role="status">
          SIMULATED {simParts.join(" and ")}: {simParts.includes("camera") ? "containers are shown by the simulator, not seen by your camera" : "weights come from the simulator, not a real scale"}.
          {snap?.time_scale && !snap.time_scale.real_time && (
            <strong> Timers are not real time{snap.time_scale.fast_timers ? ": waiting is fast-forwarded" : ""}{snap.time_scale.speed !== 1 ? ` (×${snap.time_scale.speed})` : ""}.</strong>
          )}
        </div>
      )}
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
          <CameraView snap={snap} />
          {snap && <VisionPanel snap={snap} uplink={uplink} onConfirm={() => void api.POST("/api/sessions/{sid}/confirm-ingredient", { params: { path: { sid } } })} />}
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
          ) : snap?.briefing ? (
            <BriefingCard briefing={snap.briefing} send={send} />
          ) : (
            <div className={`card step-card${paused ? " paused" : ""}`} aria-live="polite">
              <p className="step-no">Step {stepNo} of {total}{paused ? " · Paused" : ""}</p>
              <p className="step-text">{snap?.engine.step_text ?? current?.text ?? "Starting…"}</p>
              {hint && <p className="muted">{hint}</p>}
            </div>
          )}
          {snap?.step_timer && !snap.ended && <StepTimerPanel timer={snap.step_timer} send={send} />}
          {awayTimers.missed && (
            <div className="notice warn row" role="alert">
              <span className="grow">Bake time is up. Take the tray out, then say \u201cdone\u201d.</span>
              <Button onClick={awayTimers.dismiss}>OK</Button>
            </div>
          )}
          <TimerStrip timers={snap?.timers ?? []} age_s={awayTimers.age_s} />
          <div className="controls" role="group" aria-label="Session controls">
            <Button big icon={paused ? "play" : "pause"} onClick={togglePause} disabled={!snap || snap.ended} aria-keyshortcuts="Space">
              {paused ? "Resume" : "Pause"}
            </Button>
            <Button big icon="repeat" onClick={() => send("repeat")} disabled={!snap || snap.ended} aria-keyshortcuts="R">Repeat</Button>
            <Button big variant="primary" icon="next" onClick={() => send("next")} disabled={!snap || snap.ended} aria-keyshortcuts="N">Next</Button>
          </div>
          <details className="all-steps" open>
            <summary>All steps ({snap?.steps.length ?? 0})</summary>
            <ol className="progress-list" aria-label="Progress">
              {(snap?.steps ?? []).map((st) => (
                <li key={st.order} className={st.state} aria-current={st.state === "current" ? "step" : undefined}>
                  <span className="dot" aria-hidden="true">{st.state === "done" ? <Icon name="check" size={16} /> : st.order}</span>
                  <span className="grow">{st.text}</span>
                  {st.time && <span className="badge">{st.time}</span>}
                  {st.state === "skipped" && <span className="badge warn">Skipped</span>}
                  {st.state === "done" && <span className="visually-hidden"> (done)</span>}
                </li>
              ))}
            </ol>
          </details>
        </section>
      </main>
    </div>
  );
}
