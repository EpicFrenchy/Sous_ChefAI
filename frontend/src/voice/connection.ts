/**
 * Voice WebSocket connection: hello/resume, keepalive, reconnect with backoff, audio framing.
 * The WebSocket constructor and timers are injectable so this is unit-testable in Node.
 */
import {
  DEAD_AFTER_MS,
  FLAG_MUTED,
  FrameKind,
  KEEPALIVE_MS,
  type ClientMessage,
  type Frame,
  type ServerMessage,
  decodeFrame,
  encodeFrame,
  helloMessage,
  parseServerMessage,
} from "./protocol";

/** Exponential backoff: 0.5 s doubling to 10 s, ±20% jitter. */
export class Backoff {
  private attempt = 0;
  constructor(
    readonly baseMs = 500,
    readonly maxMs = 10_000,
    readonly jitter = 0.2,
    private readonly rand: () => number = Math.random,
  ) {}

  next(): number {
    const raw = Math.min(this.maxMs, this.baseMs * 2 ** this.attempt);
    this.attempt++;
    const j = 1 + this.jitter * (2 * this.rand() - 1);
    return Math.round(raw * j);
  }

  reset(): void {
    this.attempt = 0;
  }

  get attempts(): number {
    return this.attempt;
  }
}

export type ConnState = "idle" | "connecting" | "open" | "reconnecting" | "closed";

export interface WebSocketLike {
  binaryType: string;
  readyState: number;
  send(data: string | ArrayBuffer): void;
  close(code?: number): void;
  onopen: ((ev: unknown) => void) | null;
  onclose: ((ev: { code: number }) => void) | null;
  onerror: ((ev: unknown) => void) | null;
  onmessage: ((ev: { data: unknown }) => void) | null;
}

export interface Timers {
  setTimeout(fn: () => void, ms: number): unknown;
  clearTimeout(id: unknown): void;
  setInterval(fn: () => void, ms: number): unknown;
  clearInterval(id: unknown): void;
  now(): number;
}

const realTimers: Timers = {
  setTimeout: (fn, ms) => globalThis.setTimeout(fn, ms),
  clearTimeout: (id) => globalThis.clearTimeout(id as ReturnType<typeof setTimeout>),
  setInterval: (fn, ms) => globalThis.setInterval(fn, ms),
  clearInterval: (id) => globalThis.clearInterval(id as ReturnType<typeof setInterval>),
  now: () => Date.now(),
};

export interface ConnectionEvents {
  state?: (s: ConnState) => void;
  message?: (m: ServerMessage) => void;
  tts?: (f: Frame) => void;
  welcome?: (sessionId: string, resumed: boolean) => void;
}

const OPEN = 1;
const STABLE_MS = 30_000;

export class VoiceConnection {
  state: ConnState = "idle";
  sessionId: string | null;
  rttMs: number | null = null;
  private ws: WebSocketLike | null = null;
  private micSeq = 0;
  private lastRx = 0;
  private keepalive: unknown = null;
  private reconnectTimer: unknown = null;
  private stableTimer: unknown = null;
  private welcomed = false;
  private stopped = false;
  readonly backoff: Backoff;

  constructor(
    private readonly url: string,
    private readonly events: ConnectionEvents = {},
    private readonly makeSocket: (url: string) => WebSocketLike = (u) => new WebSocket(u) as unknown as WebSocketLike,
    private readonly timers: Timers = realTimers,
    backoff?: Backoff,
    sessionId: string | null = null,
  ) {
    this.backoff = backoff ?? new Backoff();
    this.sessionId = sessionId;
  }

  connect(): void {
    this.stopped = false;
    this.open(this.state === "idle" || this.state === "closed" ? "connecting" : "reconnecting");
  }

  close(): void {
    this.stopped = true;
    this.clearTimers();
    this.ws?.close(1000);
    this.ws = null;
    this.setState("closed");
  }

  /** Send one 320-sample mic frame. Frames sent while disconnected are dropped but still numbered. */
  sendAudio(samples: Int16Array, captureMs: number, muted = false): boolean {
    const seq = this.micSeq++;
    if (!this.welcomed || !this.ws || this.ws.readyState !== OPEN) return false;
    this.ws.send(encodeFrame(FrameKind.MicPcm, seq, Math.floor(captureMs), samples, muted ? FLAG_MUTED : 0));
    return true;
  }

  send(msg: ClientMessage): boolean {
    if (!this.ws || this.ws.readyState !== OPEN) return false;
    this.ws.send(JSON.stringify(msg));
    return true;
  }

  get framesSent(): number {
    return this.micSeq;
  }

  private open(state: ConnState): void {
    this.setState(state);
    this.welcomed = false;
    const ws = this.makeSocket(this.url);
    ws.binaryType = "arraybuffer";
    this.ws = ws;
    ws.onopen = () => {
      this.lastRx = this.timers.now();
      ws.send(JSON.stringify(helloMessage(this.sessionId)));
      this.startKeepalive();
    };
    ws.onmessage = (ev) => this.onMessage(ev.data);
    ws.onerror = () => {
      /* onclose follows */
    };
    ws.onclose = () => {
      if (this.ws !== ws) return;
      this.ws = null;
      this.clearTimers();
      if (this.stopped) return this.setState("closed");
      this.scheduleReconnect();
    };
  }

  private onMessage(data: unknown): void {
    this.lastRx = this.timers.now();
    if (data instanceof ArrayBuffer) {
      try {
        const f = decodeFrame(data);
        if (f.kind === FrameKind.TtsPcm) this.events.tts?.(f);
      } catch {
        /* ignore malformed frames */
      }
      return;
    }
    if (typeof data !== "string") return;
    let msg: ServerMessage;
    try {
      msg = parseServerMessage(data);
    } catch {
      return;
    }
    if (msg.type === "welcome") {
      this.sessionId = msg.session_id;
      this.welcomed = true;
      this.setState("open");
      this.stableTimer = this.timers.setTimeout(() => this.backoff.reset(), STABLE_MS);
      this.events.welcome?.(msg.session_id, msg.resumed);
    } else if (msg.type === "ping") {
      this.send({ type: "pong", t: msg.t });
    } else if (msg.type === "pong") {
      this.rttMs = this.timers.now() - msg.t;
    }
    this.events.message?.(msg);
  }

  private startKeepalive(): void {
    this.keepalive = this.timers.setInterval(() => {
      if (this.timers.now() - this.lastRx > DEAD_AFTER_MS) {
        this.ws?.close(4002);
        return;
      }
      this.send({ type: "ping", t: this.timers.now() });
    }, KEEPALIVE_MS);
  }

  private scheduleReconnect(): void {
    const delay = this.backoff.next();
    this.setState("reconnecting");
    this.reconnectTimer = this.timers.setTimeout(() => this.open("reconnecting"), delay);
  }

  private clearTimers(): void {
    if (this.keepalive !== null) this.timers.clearInterval(this.keepalive);
    if (this.reconnectTimer !== null) this.timers.clearTimeout(this.reconnectTimer);
    if (this.stableTimer !== null) this.timers.clearTimeout(this.stableTimer);
    this.keepalive = this.reconnectTimer = this.stableTimer = null;
  }

  private setState(s: ConnState): void {
    if (this.state === s) return;
    this.state = s;
    this.events.state?.(s);
  }
}
