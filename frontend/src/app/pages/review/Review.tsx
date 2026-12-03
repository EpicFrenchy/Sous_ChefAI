import { useEffect, useMemo, useRef, useState } from "react";
import { useLocation, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { api } from "../../api/client";
import type { components } from "../../api/schema";
import { formatDate, formatDuration } from "../../format";
import { downloadFile, extensionFor, getVideo, safeFilename } from "../../media/library";
import { videoTimeFor, type PendingMeta, type SyncPoint } from "../../media/recorder";
import { pendingVideo, savedMeta, useRecorder } from "../../state/recorder";
import { useRecordings } from "../../state/recordings";
import { useToasts } from "../../state/toasts";
import { Button, IconButton, Spinner } from "../../ui/controls";
import { Icon } from "../../ui/Icon";
import { TopBar } from "../../ui/TopBar";

type Session = components["schemas"]["SessionOut"];
type Notes = components["schemas"]["NotesOut"];

export interface Marker {
  t: number;
  kind: "step" | "wrong_container" | "overshoot" | "timer" | string;
  label: string;
}

const KIND_LABEL: Record<string, string> = { step: "Step", wrong_container: "Wrong container", overshoot: "Overshoot", timer: "Timer" };
const KIND_ICON: Record<string, "check" | "alert" | "timer"> = { step: "check", wrong_container: "alert", overshoot: "alert", timer: "timer" };

type StepStatus = "completed" | "skipped" | "unfinished" | "not_reached";
interface StepMetric {
  order: number; text: string; actual_s: number; expected_s: number; over_by_s: number;
  status?: StepStatus; visits?: number; timer_s?: number | null;
}
const STATUS_LABEL: Record<StepStatus, string> = { completed: "Done", skipped: "Skipped", unfinished: "Not finished", not_reached: "Not reached" };
interface Metrics {
  recipe?: string; total_s?: number; steps_completed?: number; steps_total?: number; steps?: StepMetric[];
  idle_gaps?: { from_s: number; length_s: number }[]; mixing_s?: number;
  wrong_container?: number; overshoots?: number; repeats?: number; skips?: number; pauses?: number;
}
interface Narrative { summary?: string; tips?: { text: string; metric_keys: string[] }[]; source?: string }

/** Sidecar JSON: everything needed to line up the video with what happened. */
export function sidecar(session: Session | null, markers: Marker[], sync: SyncPoint[], notes: Notes | null) {
  return {
    format: "sous-chef-session-timeline/1",
    session_id: session?.id, recipe: session?.recipe_title, started_at: session?.started_at, ended_at: session?.ended_at,
    note: "Marker t is seconds since the session started. sync maps video seconds to session seconds.",
    markers: markers.map((m) => ({ ...m, video_s: videoTimeFor(sync, m.t) })),
    sync, metrics: notes?.metrics ?? null,
  };
}

function useNotes(sid: string): Notes | null {
  const [notes, setNotes] = useState<Notes | null>(null);
  useEffect(() => {
    let alive = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let asked = false;
    const poll = async () => {
      const { data, response } = await api.GET("/api/sessions/{sid}/notes", { params: { path: { sid } } });
      if (!alive) return;
      if (response.status === 404 && !asked) {
        asked = true;
        await api.POST("/api/sessions/{sid}/notes", { params: { path: { sid } } });
      } else if (data) {
        setNotes(data);
        if (data.status !== "pending") return;
      }
      timer = setTimeout(() => void poll(), 1200);
    };
    void poll();
    return () => {
      alive = false;
      clearTimeout(timer);
    };
  }, [sid]);
  return notes;
}

function MetricsView({ m }: { m: Metrics }) {
  const facts: [string, string][] = [
    ["Total time", formatDuration(m.total_s ?? 0)],
    ["Steps completed", `${m.steps_completed ?? 0} of ${m.steps_total ?? 0}`],
    ["Mixing", formatDuration(m.mixing_s ?? 0)],
    ["Wrong container", String(m.wrong_container ?? 0)],
    ["Overshoots", String(m.overshoots ?? 0)],
    ["Repeats asked", String(m.repeats ?? 0)],
    ["Skipped steps", String(m.skips ?? 0)],
    ["Pauses", String(m.pauses ?? 0)],
  ];
  return (
    <>
      <dl className="facts-grid">
        {facts.map(([k, v]) => <div key={k}><dt>{k}</dt><dd>{v}</dd></div>)}
      </dl>
      {m.steps && m.steps.length > 0 && (
        <table className="steps-table">
          <caption className="visually-hidden">Time per step</caption>
          <thead><tr><th scope="col">Step</th><th scope="col">Took</th><th scope="col">Timer ran</th><th scope="col">Planned</th></tr></thead>
          <tbody>
            {m.steps.map((s) => {
              const reached = s.status !== "not_reached" && s.status !== "skipped";
              return (
                <tr key={s.order} className={[s.over_by_s > 0 ? "slow" : "", s.status === "not_reached" ? "muted" : ""].join(" ").trim()}>
                  <td>
                    {s.order}. {s.text}
                    {s.status && s.status !== "completed" && <span className={`badge ${s.status === "skipped" ? "warn" : ""}`}> {STATUS_LABEL[s.status]}</span>}
                    {(s.visits ?? 1) > 1 && <span className="badge"> {s.visits} visits</span>}
                  </td>
                  <td>{reached || s.actual_s > 0 ? formatDuration(s.actual_s) : "—"}{s.over_by_s > 0 && <span className="badge warn"> slower</span>}</td>
                  <td>{s.timer_s != null ? formatDuration(s.timer_s) : "—"}</td>
                  <td className="muted">~{formatDuration(s.expected_s)}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
      <p className="muted small">"Took" is measured (all visits to the step); "Timer ran" is how long the step's timer really ran; planned times are estimates (timer length, mixing window, pouring speed).</p>
    </>
  );
}

/** Review a session: video with event markers, the timeline, performance notes, save / discard, downloads. */
export function Review() {
  const { sessionId = "" } = useParams();
  const [params] = useSearchParams();
  const recId = params.get("rec");
  const nav = useNavigate();
  const loc = useLocation();
  const toast = useToasts((s) => s.show);
  const recStatus = useRecorder((s) => s.status);
  const { save, discard } = useRecorder();
  const removeRec = useRecordings((s) => s.remove);
  const [session, setSession] = useState<Session | null>(null);
  const [markers, setMarkers] = useState<Marker[]>([]);
  const [video, setVideo] = useState<{ url: string; blob: Blob } | null>(null);
  const [meta, setMeta] = useState<PendingMeta | undefined>();
  const [pending, setPending] = useState(false);
  const [loadingVideo, setLoadingVideo] = useState(true);
  const [duration, setDuration] = useState(0);
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const player = useRef<HTMLVideoElement>(null);
  const notes = useNotes(sessionId);

  useEffect(() => {
    void api.GET("/api/sessions/{sid}", { params: { path: { sid: sessionId } } }).then(({ data }) => {
      if (data) {
        setSession(data);
        setName((n) => n || `${data.recipe_title}, ${formatDate(data.started_at)}`);
      }
    });
    void api.GET("/api/sessions/{sid}/timeline", { params: { path: { sid: sessionId } } }).then(({ data }) => {
      setMarkers(((data as { markers?: Marker[] } | undefined)?.markers) ?? []);
    });
  }, [sessionId]);

  useEffect(() => {
    if (recStatus === "finalizing") return; // wait for the recorder to hand over the video
    let url: string | null = null;
    let alive = true;
    void (async () => {
      let blob: Blob | undefined;
      let m: PendingMeta | undefined;
      if (recId) {
        blob = await getVideo(recId);
        m = await savedMeta(recId);
        if (alive) setPending(false);
      } else {
        const p = await pendingVideo(sessionId);
        blob = p.blob;
        m = p.meta;
        if (alive) setPending(!!(p.blob || p.meta));
      }
      if (!alive) return;
      setMeta(m);
      if (blob) {
        url = URL.createObjectURL(blob);
        setVideo({ url, blob });
      }
      setLoadingVideo(false);
    })();
    return () => {
      alive = false;
      if (url) URL.revokeObjectURL(url);
    };
  }, [recId, sessionId, recStatus]);

  useEffect(() => {
    if (loc.hash === "#notes") document.getElementById("notes")?.scrollIntoView();
  }, [loc.hash, notes]);

  const sync = useMemo(() => meta?.sync ?? [], [meta]);
  const placed = useMemo(() => markers.map((m) => ({ ...m, v: videoTimeFor(sync, m.t) })), [markers, sync]);

  function seek(v: number | null) {
    if (v == null || !player.current) return;
    player.current.currentTime = v;
    void player.current.play().catch(() => {});
  }

  async function onSave() {
    setBusy(true);
    const id = await save(sessionId, name.trim() || "Recording");
    setBusy(false);
    if (!id) return toast("Couldn't save the recording.", "error");
    toast("Recording saved", "ok");
    nav(`/review/${sessionId}?rec=${id}`, { replace: true });
  }

  async function onDiscard() {
    if (!confirm("Discard this video? The session's notes and timeline are kept.")) return;
    await discard(sessionId);
    if (recId) await removeRec(recId);
    toast("Video discarded");
    nav("/");
  }

  const m = (notes?.metrics ?? {}) as Metrics;
  const n = (notes?.narrative ?? {}) as Narrative;
  const fname = safeFilename(name || session?.recipe_title || "session");

  return (
    <>
      <TopBar left={<IconButton icon="back" label="Home" onClick={() => nav("/")} />} />
      <main id="main" className="page review">
        <div className="row wrap">
          <div className="grow">
            <h1>{session?.recipe_title ?? "Review"}</h1>
            {session && <p className="muted">{formatDate(session.started_at)} · {formatDuration(m.total_s ?? 0)} · {session.mode === "sim" ? "SIMULATED sensors" : session.mode === "manual" ? "Manual confirmation allowed" : "Real camera"}</p>}
          </div>
          <Button variant="primary" onClick={() => nav("/")}>Done</Button>
        </div>

        <div className="review-grid">
          <section aria-labelledby="vid-h" className="stack">
            <h2 id="vid-h" className="visually-hidden">Video</h2>
            {recStatus === "finalizing" || loadingVideo ? (
              <div className="video-box"><Spinner label="Preparing the video" /></div>
            ) : video ? (
              <div className="player">
                <video ref={player} src={video.url} controls playsInline onLoadedMetadata={(e) => {
                  const v = e.currentTarget;
                  if (Number.isFinite(v.duration)) return setDuration(v.duration);
                  // MediaRecorder WebM has no duration in its header: seek to the end once to learn it.
                  setDuration(meta?.durationS ?? 0);
                  const done = () => {
                    v.removeEventListener("durationchange", done);
                    if (Number.isFinite(v.duration)) setDuration(v.duration);
                    v.currentTime = 0;
                  };
                  v.addEventListener("durationchange", done);
                  v.currentTime = 1e9;
                }} />
                {duration > 0 && (
                  <div className="rail" aria-hidden="true">
                    {placed.filter((p) => p.v != null && p.v <= duration).map((p, k) => (
                      <button key={k} type="button" tabIndex={-1} className={`tick ${p.kind}`} style={{ left: `${(p.v! / duration) * 100}%` }}
                        title={p.label} onClick={() => seek(p.v)} />
                    ))}
                  </div>
                )}
              </div>
            ) : (
              <div className="video-box muted">No video for this session{recId ? " on this device" : ""}. The timeline and notes are below.</div>
            )}

            {pending && (
              <div className="card stack save-box">
                <div className="field">
                  <label htmlFor="rec-name">Name</label>
                  <input id="rec-name" className="input" value={name} onChange={(e) => setName(e.target.value)} />
                </div>
                <div className="row actions">
                  <Button variant="danger" onClick={() => void onDiscard()} disabled={busy}>Discard</Button>
                  <Button variant="primary" onClick={() => void onSave()} disabled={busy || !video}>Save recording</Button>
                </div>
                <p className="muted small">Videos stay in this browser unless you turn on cloud copies in Settings.</p>
              </div>
            )}

            <div className="row wrap">
              {video && <Button icon="download" onClick={() => downloadFile(video.blob, `${fname}.${extensionFor(video.blob.type)}`)}>Download video</Button>}
              <Button icon="download" onClick={() => downloadFile(new Blob([JSON.stringify(sidecar(session, markers, sync, notes), null, 2)], { type: "application/json" }), `${fname}.timeline.json`)}>
                Download timeline
              </Button>
              <a className="btn ghost" href={`/api/sessions/${sessionId}/log`} download={`${fname}.session.jsonl`}>Session log</a>
              {recId && !pending && <Button variant="ghost" icon="trash" onClick={() => void onDiscard()}>Delete video</Button>}
            </div>

            <section aria-labelledby="tl-h" className="card">
              <h2 id="tl-h">Timeline</h2>
              {placed.length === 0 && <p className="muted">No events recorded.</p>}
              <ol className="timeline">
                {placed.map((p, k) => (
                  <li key={k} className={p.kind}>
                    <button type="button" className="tl-item" onClick={() => seek(p.v)} disabled={!video || p.v == null}>
                      <span className="tl-time">{formatDuration(p.t)}</span>
                      <Icon name={KIND_ICON[p.kind] ?? "check"} size={18} />
                      <span className="tl-kind">{KIND_LABEL[p.kind] ?? p.kind}</span>
                      <span className="grow tl-label">{p.label}</span>
                    </button>
                  </li>
                ))}
              </ol>
            </section>
          </section>

          <section id="notes" aria-labelledby="notes-h" className="card stack notes">
            <h2 id="notes-h">Performance notes</h2>
            {!notes || notes.status === "pending" ? <Spinner label="Writing notes" /> : notes.status === "failed" ? (
              <p className="notice warn">Couldn't write the notes for this session.</p>
            ) : (
              <>
                <p className="summary">{n.summary}</p>
                {n.tips && n.tips.length > 0 && (
                  <ul className="tips">{n.tips.map((t, k) => <li key={k}>{t.text}</li>)}</ul>
                )}
                <p className="muted small">{n.source === "llm" ? "Written by an AI from the measurements below, and checked against them." : "Written from the measurements below."}</p>
                <MetricsView m={m} />
              </>
            )}
          </section>
        </div>
      </main>
    </>
  );
}
