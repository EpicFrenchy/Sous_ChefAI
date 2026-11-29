// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from "vitest";
import { MemoryChunks } from "./chunks";
import { MIME_CANDIDATES, pickMime, SessionRecorder, storageCheck, videoTimeFor } from "./recorder";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("mime choice", () => {
  it("takes the first supported type in order", () => {
    vi.stubGlobal("MediaRecorder", class {});
    expect(pickMime((m) => m.startsWith("video/mp4"))).toBe("video/mp4;codecs=avc1,mp4a");
    expect(pickMime(() => true)).toBe(MIME_CANDIDATES[0]);
    expect(pickMime(() => false)).toBeNull();
  });
  it("is null without MediaRecorder", () => {
    vi.stubGlobal("MediaRecorder", undefined);
    expect(pickMime(() => true)).toBeNull();
  });
});

describe("video time", () => {
  const sync = [{ video_s: 0, session_t: 10 }, { video_s: 10, session_t: 30 }, { video_s: 20, session_t: 40 }];
  it("interpolates between sync points (sessions can run faster than real time)", () => {
    expect(videoTimeFor(sync, 20)).toBe(5);
    expect(videoTimeFor(sync, 35)).toBe(15);
    expect(videoTimeFor(sync, 5)).toBe(0);
    expect(videoTimeFor(sync, 99)).toBe(20);
    expect(videoTimeFor([], 3)).toBeNull();
  });
});

describe("storage check", () => {
  it("refuses below the free-space floor with a plain message", async () => {
    vi.stubGlobal("navigator", { storage: { estimate: async () => ({ quota: 300e6, usage: 100e6 }) } });
    const r = await storageCheck();
    expect(r.ok).toBe(false);
    expect(r.message).toMatch(/Only 200 MB free/);
  });
  it("passes with room", async () => {
    vi.stubGlobal("navigator", { storage: { estimate: async () => ({ quota: 10e9, usage: 1e9 }) } });
    expect((await storageCheck()).ok).toBe(true);
  });
});

class FakeMR {
  static last: FakeMR;
  state: "inactive" | "recording" = "inactive";
  ondataavailable: ((e: { data: Blob }) => void) | null = null;
  onerror: (() => void) | null = null;
  private stopFns: (() => void)[] = [];
  constructor(public stream: unknown, public opts: { mimeType: string }) {
    FakeMR.last = this;
  }
  start() {
    this.state = "recording";
  }
  requestData() {
    this.ondataavailable?.({ data: new Blob(["flush"]) });
  }
  emit(text: string) {
    this.ondataavailable?.({ data: new Blob([text]) });
  }
  addEventListener(_: string, fn: () => void) {
    this.stopFns.push(fn);
  }
  stop() {
    this.emit("last");
    this.state = "inactive";
    this.stopFns.forEach((f) => f());
  }
}

describe("session recorder", () => {
  it("stores chunks as they arrive, keeps sync points, and assembles on stop", async () => {
    vi.stubGlobal("MediaRecorder", FakeMR);
    let now = 0;
    const store = new MemoryChunks();
    const rec = new SessionRecorder("s1", "Pancakes", "video/webm;codecs=vp8,opus", store, { onError: () => {} }, () => now);
    rec.start({} as MediaStream);
    expect(FakeMR.last.opts.mimeType).toBe("video/webm;codecs=vp8,opus");
    rec.sync(3);
    now = 1500;
    FakeMR.last.emit("a");
    rec.sync(6);
    now = 1700;
    rec.sync(7); // too soon after the last point
    now = 2600;
    FakeMR.last.emit("b");
    rec.sync(9);
    // Backgrounding flushes what the recorder holds and marks the recording interrupted.
    vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
    document.dispatchEvent(new Event("visibilitychange"));
    expect(rec.meta.state).toBe("interrupted");
    const blob = await rec.stop();
    const text = await new Promise<string>((r) => {
      const fr = new FileReader();
      fr.onload = () => r(String(fr.result));
      fr.readAsText(blob);
    });
    expect(text).toBe("abflushlast");
    expect(blob.type).toBe("video/webm");
    expect(rec.meta.sync).toEqual([{ video_s: 0, session_t: 3 }, { video_s: 1.5, session_t: 6 }, { video_s: 2.6, session_t: 9 }]);
    expect(rec.meta.state).toBe("finished");
    expect(rec.meta.durationS).toBeCloseTo(2.6);
  });
});
