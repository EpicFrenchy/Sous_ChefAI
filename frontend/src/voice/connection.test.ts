import { describe, expect, it } from "vitest";
import { Backoff, type Timers, VoiceConnection, type WebSocketLike } from "./connection";
import { FrameKind, decodeFrame, encodeFrame } from "./protocol";

class FakeTimers implements Timers {
  t = 0;
  private seq = 0;
  private jobs = new Map<number, { at: number; fn: () => void; every?: number }>();
  setTimeout(fn: () => void, ms: number) {
    const id = ++this.seq;
    this.jobs.set(id, { at: this.t + ms, fn });
    return id;
  }
  clearTimeout(id: unknown) {
    this.jobs.delete(id as number);
  }
  setInterval(fn: () => void, ms: number) {
    const id = ++this.seq;
    this.jobs.set(id, { at: this.t + ms, fn, every: ms });
    return id;
  }
  clearInterval(id: unknown) {
    this.jobs.delete(id as number);
  }
  now() {
    return this.t;
  }
  advance(ms: number) {
    const end = this.t + ms;
    for (;;) {
      const due = [...this.jobs.entries()].filter(([, j]) => j.at <= end).sort((a, b) => a[1].at - b[1].at)[0];
      if (!due) break;
      const [id, job] = due;
      this.t = job.at;
      if (job.every) job.at += job.every;
      else this.jobs.delete(id);
      job.fn();
    }
    this.t = end;
  }
}

class FakeSocket implements WebSocketLike {
  static all: FakeSocket[] = [];
  binaryType = "blob";
  readyState = 0;
  sent: (string | ArrayBuffer)[] = [];
  onopen: ((ev: unknown) => void) | null = null;
  onclose: ((ev: { code: number }) => void) | null = null;
  onerror: ((ev: unknown) => void) | null = null;
  onmessage: ((ev: { data: unknown }) => void) | null = null;
  constructor(readonly url: string) {
    FakeSocket.all.push(this);
  }
  send(d: string | ArrayBuffer) {
    this.sent.push(d);
  }
  close() {
    this.readyState = 3;
    this.onclose?.({ code: 1006 });
  }
  open() {
    this.readyState = 1;
    this.onopen?.({});
  }
  server(msg: object) {
    this.onmessage?.({ data: JSON.stringify(msg) });
  }
  json(): { type: string; [k: string]: unknown }[] {
    return this.sent.filter((s): s is string => typeof s === "string").map((s) => JSON.parse(s));
  }
}

const welcome = (sid: string, resumed = false) => ({ type: "welcome", protocol: 1, session_id: sid, resumed, sample_rate: 16000, frame_samples: 320, keepalive_s: 10, resume_ttl_s: 60 });

function setup() {
  FakeSocket.all = [];
  const timers = new FakeTimers();
  const states: string[] = [];
  const conn = new VoiceConnection("ws://x/ws/voice", { state: (s) => states.push(s) }, (u) => new FakeSocket(u), timers, new Backoff(500, 10000, 0.2, () => 0.5));
  return { conn, timers, states };
}

describe("Backoff", () => {
  it("doubles to the cap with jitter and resets", () => {
    const b = new Backoff(500, 10000, 0.2, () => 0.5);
    expect([b.next(), b.next(), b.next(), b.next(), b.next(), b.next(), b.next()]).toEqual([500, 1000, 2000, 4000, 8000, 10000, 10000]);
    b.reset();
    expect(b.next()).toBe(500);
    const lo = new Backoff(1000, 10000, 0.2, () => 0);
    expect(lo.next()).toBe(800);
  });
});

describe("VoiceConnection", () => {
  it("says hello, opens on welcome, sends audio frames", () => {
    const { conn, states } = setup();
    conn.connect();
    const ws = FakeSocket.all[0] as FakeSocket;
    ws.open();
    expect(ws.json()[0]).toMatchObject({ type: "hello", session_id: null });
    expect(conn.sendAudio(new Int16Array(320), 1234)).toBe(false); // before welcome
    ws.server(welcome("s1"));
    expect(states).toEqual(["connecting", "open"]);
    expect(conn.sendAudio(new Int16Array(320), 1234.7)).toBe(true);
    const bin = ws.sent.find((s): s is ArrayBuffer => s instanceof ArrayBuffer) as ArrayBuffer;
    const f = decodeFrame(bin);
    expect(f.kind).toBe(FrameKind.MicPcm);
    expect(f.seq).toBe(1); // seq 0 was dropped before welcome
    expect(f.ref).toBe(1234);
  });

  it("reconnects with backoff and resumes the session", () => {
    const { conn, timers, states } = setup();
    conn.connect();
    (FakeSocket.all[0] as FakeSocket).open();
    (FakeSocket.all[0] as FakeSocket).server(welcome("s1"));
    (FakeSocket.all[0] as FakeSocket).close();
    expect(states.at(-1)).toBe("reconnecting");
    timers.advance(499);
    expect(FakeSocket.all).toHaveLength(1);
    timers.advance(1);
    expect(FakeSocket.all).toHaveLength(2);
    const ws2 = FakeSocket.all[1] as FakeSocket;
    ws2.close(); // fails again: next delay doubles
    timers.advance(999);
    expect(FakeSocket.all).toHaveLength(2);
    timers.advance(1);
    const ws3 = FakeSocket.all[2] as FakeSocket;
    ws3.open();
    expect(ws3.json()[0]).toMatchObject({ type: "hello", session_id: "s1" });
    ws3.server(welcome("s1", true));
    expect(states.at(-1)).toBe("open");
    timers.advance(30_000); // stable: backoff resets
    expect(conn.backoff.attempts).toBe(0);
  });

  it("pings, answers server pings, and drops a dead connection", () => {
    const { timers } = setup();
    const conn = new VoiceConnection("ws://x", {}, (u) => new FakeSocket(u), timers, new Backoff(500, 10000, 0, () => 0.5));
    conn.connect();
    const ws = FakeSocket.all[0] as FakeSocket;
    ws.open();
    ws.server(welcome("s1"));
    ws.server({ type: "ping", t: 7 });
    expect(ws.json().some((m) => m.type === "pong" && m.t === 7)).toBe(true);
    timers.advance(10_000);
    expect(ws.json().some((m) => m.type === "ping")).toBe(true);
    ws.server({ type: "pong", t: timers.now() - 25 });
    expect(conn.rttMs).toBe(25);
    timers.advance(40_000); // >30 s silent at the 50 s keepalive tick: closed
    expect(ws.readyState).toBe(3);
    expect(conn.state).toBe("reconnecting");
  });

  it("close() stops reconnecting", () => {
    const { conn, timers } = setup();
    conn.connect();
    (FakeSocket.all[0] as FakeSocket).open();
    conn.close();
    timers.advance(60_000);
    expect(FakeSocket.all).toHaveLength(1);
    expect(conn.state).toBe("closed");
  });

  it("delivers TTS frames", () => {
    FakeSocket.all = [];
    const got: number[] = [];
    const conn = new VoiceConnection("ws://x", { tts: (f) => got.push(f.ref) }, (u) => new FakeSocket(u), new FakeTimers());
    conn.connect();
    const ws = FakeSocket.all[0] as FakeSocket;
    ws.open();
    ws.onmessage?.({ data: encodeFrame(FrameKind.TtsPcm, 0, 99, new Int16Array(10)) });
    ws.onmessage?.({ data: new ArrayBuffer(3) }); // malformed: ignored
    expect(got).toEqual([99]);
  });
});
