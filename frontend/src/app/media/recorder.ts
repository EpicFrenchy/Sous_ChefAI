// Session video recording with MediaRecorder.
import { chunkStore, type ChunkStore } from "./chunks";
import { idbDelete, idbGet, idbKeys, idbPut } from "./idb";

/** Tried in order; the first the browser supports wins. */
export const MIME_CANDIDATES = [
  "video/webm;codecs=vp9,opus",
  "video/webm;codecs=vp8,opus",
  "video/webm",
  "video/mp4;codecs=avc1,mp4a",
  "video/mp4",
];

export function pickMime(isSupported: (m: string) => boolean = (m) => MediaRecorder.isTypeSupported(m)): string | null {
  if (typeof MediaRecorder === "undefined") return null;
  return MIME_CANDIDATES.find((m) => isSupported(m)) ?? null;
}

/** Below this much free space we don't start (about 15 min of 720p). */
export const MIN_FREE_BYTES = 400 * 1024 * 1024;

export async function storageCheck(): Promise<{ ok: boolean; freeBytes: number | null; message: string }> {
  try {
    const est = await navigator.storage?.estimate?.();
    if (!est?.quota) return { ok: true, freeBytes: null, message: "" };
    const free = est.quota - (est.usage ?? 0);
    if (free < MIN_FREE_BYTES) {
      return {
        ok: false, freeBytes: free,
        message: `Only ${Math.round(free / 1e6)} MB free for recordings in this browser. Delete old recordings or free up space; cooking still works without video.`,
      };
    }
    return { ok: true, freeBytes: free, message: "" };
  } catch {
    return { ok: true, freeBytes: null, message: "" };
  }
}

/** A pair of clocks: so many seconds into the video = this session time. */
export interface SyncPoint {
  video_s: number;
  session_t: number;
}

export interface PendingMeta {
  id: string; // = session id
  sessionId: string;
  recipe: string;
  mime: string;
  startedAt: number;
  durationS: number;
  sync: SyncPoint[];
  state: "recording" | "interrupted" | "finished";
  chunkKind: ChunkStore["kind"];
}

export async function savePendingMeta(m: PendingMeta): Promise<void> {
  try {
    await idbPut("meta", m.id, m);
  } catch {
    /* no IndexedDB: the recording just can't be recovered after a reload */
  }
}

export async function pendingRecordings(): Promise<PendingMeta[]> {
  try {
    const keys = await idbKeys("meta");
    const all = await Promise.all(keys.map((k) => idbGet<PendingMeta>("meta", k)));
    return all.filter((m): m is PendingMeta => !!m);
  } catch {
    return [];
  }
}

export async function dropPending(id: string): Promise<void> {
  await chunkStore().drop(id).catch(() => {});
  await idbDelete("meta", id).catch(() => {});
}

/** Grab one frame of a stream as a JPEG thumbnail. */
export async function grabThumbnail(stream: MediaStream, width = 480): Promise<Blob | undefined> {
  try {
    const v = document.createElement("video");
    v.muted = true;
    v.playsInline = true;
    v.srcObject = stream;
    await v.play();
    await new Promise((r) => setTimeout(r, 300));
    const h = Math.round((v.videoHeight / Math.max(1, v.videoWidth)) * width) || Math.round(width * 0.5625);
    const c = document.createElement("canvas");
    c.width = width;
    c.height = h;
    c.getContext("2d")?.drawImage(v, 0, 0, width, h);
    v.pause();
    v.srcObject = null;
    return await new Promise<Blob | undefined>((r) => c.toBlob((b) => r(b ?? undefined), "image/jpeg", 0.8));
  } catch {
    return undefined;
  }
}

/** Keeps the screen on while cooking, re-acquired after the tab comes back. */
export class ScreenAwake {
  private lock: { release: () => Promise<void> } | null = null;
  private onVis = () => {
    if (document.visibilityState === "visible") void this.acquire();
  };
  async acquire(): Promise<void> {
    try {
      const wl = (navigator as unknown as { wakeLock?: { request: (t: "screen") => Promise<{ release: () => Promise<void> }> } }).wakeLock;
      if (wl && !this.lock) this.lock = await wl.request("screen");
      document.addEventListener("visibilitychange", this.onVis);
    } catch {
      /* not supported or denied: the screen may sleep */
    }
  }
  release(): void {
    document.removeEventListener("visibilitychange", this.onVis);
    void this.lock?.release().catch(() => {});
    this.lock = null;
  }
}

export interface RecorderEvents {
  onError: (message: string) => void;
}

/** Records a stream in 1 s chunks to a ChunkStore, with sync points for the review markers. */
export class SessionRecorder {
  private mr: MediaRecorder | null = null;
  private seq = 0;
  private writes: Promise<void> = Promise.resolve();
  private t0: number | null = null;
  readonly meta: PendingMeta;
  private onHide = () => this.background();

  constructor(
    sessionId: string,
    recipe: string,
    readonly mime: string,
    private readonly store: ChunkStore = chunkStore(),
    private readonly events: RecorderEvents = { onError: () => {} },
    private readonly now: () => number = () => performance.now(),
  ) {
    this.meta = {
      id: sessionId, sessionId, recipe, mime, startedAt: Date.now(), durationS: 0, sync: [], state: "recording", chunkKind: store.kind,
    };
  }

  get recording(): boolean {
    return this.mr?.state === "recording";
  }

  elapsed(): number {
    return this.t0 === null ? 0 : (this.now() - this.t0) / 1000;
  }

  start(stream: MediaStream): void {
    this.mr = new MediaRecorder(stream, { mimeType: this.mime, videoBitsPerSecond: 2_500_000 });
    this.mr.ondataavailable = (e) => {
      if (!e.data || e.data.size === 0) return;
      const seq = this.seq++;
      this.writes = this.writes.then(() => this.store.put(this.meta.id, seq, e.data)).catch(() => {
        this.events.onError("Couldn't save part of the video (storage full?). Cooking continues.");
      });
      this.meta.durationS = this.elapsed();
      void savePendingMeta(this.meta);
    };
    this.mr.onerror = () => this.events.onError("The recorder stopped unexpectedly. Cooking continues.");
    this.t0 = this.now();
    this.mr.start(1000);
    void savePendingMeta(this.meta);
    document.addEventListener("visibilitychange", this.onHide);
    window.addEventListener("pagehide", this.onHide);
  }

  /** Remember that the video at this moment shows session time ``t``. */
  sync(sessionT: number): void {
    const last = this.meta.sync.at(-1);
    if (this.t0 === null || (last && this.elapsed() - last.video_s < 1)) return;
    this.meta.sync.push({ video_s: +this.elapsed().toFixed(2), session_t: sessionT });
  }

  private background(): void {
    if (document.visibilityState === "hidden" && this.recording) {
      this.mr?.requestData();
      this.meta.state = "interrupted"; // until we see the page again
      void savePendingMeta(this.meta);
    } else if (document.visibilityState === "visible" && this.meta.state === "interrupted") {
      this.meta.state = "recording";
      void savePendingMeta(this.meta);
    }
  }

  /** Stop and return the whole video (chunks stay stored until saved or discarded). */
  async stop(): Promise<Blob> {
    document.removeEventListener("visibilitychange", this.onHide);
    window.removeEventListener("pagehide", this.onHide);
    if (this.mr && this.mr.state !== "inactive") {
      await new Promise<void>((resolve) => {
        this.mr!.addEventListener("stop", () => resolve(), { once: true });
        this.mr!.stop();
      });
    }
    await this.writes;
    this.meta.durationS = this.elapsed();
    this.meta.state = "finished";
    await savePendingMeta(this.meta);
    return this.store.assemble(this.meta.id, this.mime.split(";")[0]!);
  }
}

/** Seconds into the video for a session time, interpolated between sync points. */
export function videoTimeFor(sync: SyncPoint[], sessionT: number): number | null {
  if (!sync.length) return null;
  if (sync.length === 1 || sessionT <= sync[0]!.session_t) return Math.max(0, sync[0]!.video_s - (sync[0]!.session_t - sessionT));
  for (let i = 1; i < sync.length; i++) {
    const a = sync[i - 1]!;
    const b = sync[i]!;
    if (sessionT <= b.session_t) {
      const span = b.session_t - a.session_t;
      return span > 0 ? a.video_s + ((sessionT - a.session_t) / span) * (b.video_s - a.video_s) : a.video_s;
    }
  }
  const z = sync.at(-1)!;
  return z.video_s;
}
