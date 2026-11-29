import { create } from "zustand";
import { api } from "../api/client";
import { chunkStore, MemoryChunks } from "../media/chunks";
import { idbDelete } from "../media/idb";
import { deleteLocal, getThumbnail, getVideo, saveLocal } from "../media/library";
import {
  dropPending, grabThumbnail, pendingRecordings, pickMime, savePendingMeta, ScreenAwake, SessionRecorder, storageCheck, type PendingMeta,
} from "../media/recorder";
import { useRecordings } from "./recordings";
import { useSettings } from "./settings";

export type RecStatus = "idle" | "recording" | "finalizing" | "ready" | "off" | "error";

const pendingKey = (sid: string) => `pending:${sid}`;

interface RecorderState {
  status: RecStatus;
  message: string;
  sessionId: string | null;
  recorder: SessionRecorder | null;
  awake: ScreenAwake | null;
  start: (sessionId: string, recipe: string, camera: MediaStream | null, mic: MediaStream | null) => Promise<void>;
  sync: (sessionT: number) => void;
  finish: () => Promise<void>;
  save: (sessionId: string, name: string) => Promise<string | null>;
  discard: (sessionId: string) => Promise<void>;
  recover: (meta: PendingMeta) => Promise<void>;
}

/** Upload a saved recording when the user chose cloud copies (signed, short-lived URL). */
async function uploadCopy(id: string, blob: Blob): Promise<boolean> {
  const { data } = await api.POST("/api/me/recordings/{rid}/upload-url", { params: { path: { rid: id } } });
  const url = (data as { url?: string } | undefined)?.url;
  if (!url) return false;
  const r = await fetch(url, { method: "PUT", body: blob, headers: { "content-type": blob.type || "video/webm" } });
  return r.ok;
}

export const useRecorder = create<RecorderState>((set, get) => ({
  status: "idle",
  message: "",
  sessionId: null,
  recorder: null,
  awake: null,
  async start(sessionId, recipe, camera, mic) {
    if (get().sessionId === sessionId && get().status !== "idle") return;
    const awake = new ScreenAwake();
    void awake.acquire();
    set({ sessionId, awake, status: "off", message: "" });
    if (!useSettings.getState().settings.recording_enabled) return set({ message: "Recording is off (Settings → Recording)." });
    if (!camera) return set({ message: "No camera, so no video." });
    const mime = pickMime();
    if (!mime) return set({ message: "This browser can't record video. Cooking works normally." });
    const space = await storageCheck();
    if (!space.ok) return set({ status: "off", message: space.message });
    const stream = new MediaStream([...camera.getVideoTracks(), ...(mic?.getAudioTracks() ?? [])]);
    let store = chunkStore();
    let rec = new SessionRecorder(sessionId, recipe, mime, store, { onError: (m) => set({ message: m }) });
    try {
      rec.start(stream);
    } catch {
      store = new MemoryChunks();
      rec = new SessionRecorder(sessionId, recipe, mime, store, { onError: (m) => set({ message: m }) });
      rec.start(stream);
    }
    set({ recorder: rec, status: "recording" });
    const thumb = await grabThumbnail(camera);
    if (thumb) await saveLocal(pendingKey(sessionId), new Blob([], { type: mime }), thumb).catch(() => {});
  },
  sync(t) {
    get().recorder?.sync(t);
  },
  async finish() {
    const { recorder, awake, sessionId } = get();
    awake?.release();
    if (!recorder || !sessionId) {
      set({ awake: null, status: get().status === "recording" ? "idle" : get().status });
      return;
    }
    set({ status: "finalizing", recorder: null, awake: null });
    try {
      const blob = await recorder.stop();
      const thumb = await getThumbnail(pendingKey(sessionId));
      await saveLocal(pendingKey(sessionId), blob, thumb);
      await chunkStore().drop(sessionId).catch(() => {});
      set({ status: "ready" });
    } catch {
      set({ status: "error", message: "Couldn't finish the video. The session and notes are saved." });
    }
  },
  async save(sessionId, name) {
    const blob = await getVideo(pendingKey(sessionId));
    const metas = await pendingRecordings();
    const meta = metas.find((m) => m.id === sessionId);
    const { data } = await api.POST("/api/me/recordings", {
      body: { name, session_id: sessionId, duration_s: Math.round(meta?.durationS ?? 0), size_bytes: blob?.size ?? 0, mime: meta?.mime.split(";")[0] ?? blob?.type ?? "" },
    });
    if (!data) return null;
    if (blob) {
      await saveLocal(data.id, blob, await getThumbnail(pendingKey(sessionId)));
      if (meta) await savePendingMeta({ ...meta, id: `saved:${data.id}`, state: "finished" }).catch(() => {});
    }
    await deleteLocal(pendingKey(sessionId));
    await idbDelete("meta", sessionId).catch(() => {});
    useRecordings.getState().add(data);
    if (blob && useSettings.getState().settings.recording_storage === "cloud") {
      const ok = await uploadCopy(data.id, blob);
      set({ message: ok ? "Saved, and a copy was uploaded." : "Saved on this device. The cloud copy failed; try again from Settings." });
      void useRecordings.getState().load();
    }
    set({ status: "idle", sessionId: null });
    return data.id;
  },
  async discard(sessionId) {
    await deleteLocal(pendingKey(sessionId));
    await dropPending(sessionId);
    set({ status: "idle", sessionId: null, message: "" });
  },
  async recover(meta) {
    const store = chunkStore();
    const blob = await store.assemble(meta.id, meta.mime.split(";")[0]!);
    await saveLocal(pendingKey(meta.id), blob, await getThumbnail(pendingKey(meta.id)));
    await store.drop(meta.id).catch(() => {});
    await savePendingMeta({ ...meta, state: "finished" });
  },
}));

/** Pending video for a session (saved by finish or recover), and its sync points. */
export async function pendingVideo(sessionId: string): Promise<{ blob?: Blob; meta?: PendingMeta }> {
  const [blob, metas] = await Promise.all([getVideo(pendingKey(sessionId)), pendingRecordings()]);
  return { blob: blob && blob.size > 0 ? blob : undefined, meta: metas.find((m) => m.id === sessionId) };
}

/** Sync points of a saved recording (kept under ``saved:<id>``). */
export async function savedMeta(recId: string): Promise<PendingMeta | undefined> {
  return (await pendingRecordings()).find((m) => m.id === `saved:${recId}`);
}
