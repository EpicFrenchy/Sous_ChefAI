// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from "vitest";
import { TtsPlayer } from "./player";
import { FrameKind } from "./protocol";

class FakeCtx extends EventTarget {
  state: AudioContextState = "suspended";
  currentTime = 0;
  destination = {};
  createGain() {
    return { gain: { value: 1 }, connect() {} };
  }
  createBuffer(_c: number, n: number, rate: number) {
    return { duration: n / rate, getChannelData: () => new Float32Array(n) };
  }
  createBufferSource() {
    return { buffer: null, connect() {}, start() {}, stop() {} };
  }
}

afterEach(() => vi.useRealTimers());

describe("tts player", () => {
  it("doesn't claim to be speaking while audio is switched off, and does once it's on", () => {
    vi.useFakeTimers();
    const ctx = new FakeCtx();
    const events: string[] = [];
    const p = new TtsPlayer(ctx as unknown as AudioContext, (e) => events.push(e));
    p.begin(1, 22050);
    p.chunk({ kind: FrameKind.TtsPcm, flags: 0, seq: 0, ref: 1, samples: new Int16Array(2205) }, false);
    vi.advanceTimersByTime(100);
    expect(events).toEqual([]);
    ctx.state = "running";
    ctx.dispatchEvent(new Event("statechange"));
    expect(events).toEqual(["started"]);
  });

  it("reports started right away when audio runs", () => {
    vi.useFakeTimers();
    const ctx = new FakeCtx();
    ctx.state = "running";
    const events: string[] = [];
    const p = new TtsPlayer(ctx as unknown as AudioContext, (e) => events.push(e));
    p.begin(2, 22050);
    p.chunk({ kind: FrameKind.TtsPcm, flags: 1, seq: 0, ref: 2, samples: new Int16Array(2205) }, true);
    vi.advanceTimersByTime(500);
    expect(events).toEqual(["started", "ended"]);
  });
});
