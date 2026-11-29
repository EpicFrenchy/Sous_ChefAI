import { useEffect } from "react";
import { useMedia } from "../state/media";
import { useRecorder } from "../state/recorder";
import { useSettings } from "../state/settings";
import type { Snapshot } from "./cookSocket";

function clock(s: number): string {
  const t = Math.floor(s);
  return `${Math.floor(t / 60)}:${String(t % 60).padStart(2, "0")}`;
}

/** Starts recording with the session, keeps the video in sync with session time, stops at the end. */
export function RecorderBadge({ sessionId, snap, recipe }: { sessionId: string; snap: Snapshot | null; recipe: string }) {
  const { status, message, recorder, start, sync, finish } = useRecorder();
  const camera = useMedia((s) => s.camera);
  const mic = useMedia((s) => s.mic);
  const loadSettings = useSettings((s) => s.load);
  const loaded = useSettings((s) => s.loaded);

  useEffect(() => {
    if (!loaded) void loadSettings();
  }, [loaded, loadSettings]);

  const ready = !!snap && !snap.ended && loaded;
  useEffect(() => {
    if (ready) void start(sessionId, recipe, camera, mic);
  }, [ready, sessionId, recipe, camera, mic, start]);

  useEffect(() => {
    if (snap) sync(snap.t);
  }, [snap, sync]);

  useEffect(() => {
    if (snap?.ended) void finish();
  }, [snap?.ended, finish]);
  useEffect(() => () => void useRecorder.getState().finish(), []);

  if (status === "recording") {
    return <span className="badge rec" role="status"><span className="rec-dot" aria-hidden="true" /> Recording {clock(recorder?.elapsed() ?? 0)}</span>;
  }
  if (status === "finalizing") return <span className="badge" role="status">Saving video…</span>;
  if (message) return <span className="badge warn" role="status" title={message}>Not recording</span>;
  return null;
}
