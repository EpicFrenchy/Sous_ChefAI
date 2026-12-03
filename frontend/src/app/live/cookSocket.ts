// /ws/cook/{id}: snapshots of a cooking session (about 5 per second) and button commands.
import type { CaptionLine } from "../ui/feedback";

export interface Detection {
  label: string;
  tag: number;
  simulated?: boolean;
  presented?: boolean;
  /** Simulated detections: a normalized box [x, y, w, h]. */
  box?: [number, number, number, number];
  /** Real detections: the tag's four corners in camera-frame pixels. */
  corners?: [number, number][];
}

export type VisionMode = "real" | "simulated" | "manual";

export interface DetectionState {
  state: "idle" | "looking" | "candidate" | "wrong" | "confirmed";
  candidate: { marker_id: number; ingredient: string; frames: number; needed: number } | null;
  wrong: { marker_id: number; ingredient: string } | null;
  unregistered: number[];
}

export interface CameraState {
  receiving: boolean;
  fps: number | null;
  frame_size: [number, number] | null;
  quality: { brightness: number; glare_fraction: number; glare: boolean; dark: boolean } | null;
}

export interface StepLine {
  order: number;
  text: string;
  state: "done" | "skipped" | "current" | "todo";
  /** setup / add / mix / shape / cook / wait / finish. */
  type?: string;
  /** "9 to 11 min", "about 2 min" (mixing), or absent. */
  time?: string | null;
}

export interface TimerLine {
  id: string;
  label: string;
  remaining_s: number;
  /** Frozen by "wait" (the current step's timer only). */
  paused?: boolean;
  /** The current step's own timer (as opposed to the oven or a timer you set). */
  step?: boolean;
  /** The bake: a step timer shown with the oven timers ("Baking"), started or not. */
  background?: boolean;
  state?: "not_started" | "running" | "paused" | "finished" | "cancelled";
}

/** The current step's own duration timer ("beat for 3 minutes"), controlled by voice or buttons. */
export interface StepTimer {
  phase: "ready" | "running" | "paused" | "done";
  label: string;
  seconds: number;
  remaining_s: number | null;
  /** A range step ("9 to 11 minutes"): the timer runs to the low end, then a check. */
  range?: string | null;
  /** The low-end check was given; the timer now runs to the high end. */
  checked?: boolean;
  /** The bake: its time shows in the timer strip; this card only has Start / Pause / Resume. */
  background?: boolean;
}

export interface Snapshot {
  type: "snapshot";
  t: number;
  session_id: string;
  simulated: boolean;
  capabilities: { scale: boolean; camera: boolean; voice: boolean };
  ended: boolean;
  end_reason: string;
  paused: boolean;
  weight: { connected?: boolean; net?: number | null; target?: number | null; stable?: boolean; eta?: number | null };
  left_to_add: number | null;
  engine: { status?: string; step?: number; steps?: number; step_text?: string; weight_phase?: string | null; mix_phase?: string | null };
  mixing: { score?: number; phase?: string; [k: string]: unknown };
  steps: StepLine[];
  timers: TimerLine[];
  step_timer?: StepTimer | null;
  /** Chimes played so far; the screen plays one each time it goes up. */
  chimes?: number;
  captions: CaptionLine[];
  detections: Detection[];
  vision_mode?: VisionMode;
  camera_simulated?: boolean;
  /** Simulated time (simulated sessions only; always shown on the SIMULATED banner). */
  time_scale?: { speed: number; fast_timers: boolean; real_time: boolean };
  scale_simulated?: boolean;
  expected?: { ingredient: string; marker_id: number | null } | null;
  detection?: DetectionState;
  camera?: CameraState;
  manual_allowed?: boolean;
  /** The read-out before step 1 (null once cooking starts); ``asked``: "read it first?" */
  briefing?: { text: string | null; asked: boolean } | null;
}

export type CookStatus = "connecting" | "open" | "reconnecting" | "closed" | "not_found";

export function wsUrl(path: string): string {
  return `${location.protocol === "https:" ? "wss" : "ws"}://${location.host}${path}`;
}

/** Connects, reconnects with backoff, and delivers snapshots. */
export class CookSocket {
  private ws: WebSocket | null = null;
  private stopped = false;
  private attempt = 0;
  private timer: ReturnType<typeof setTimeout> | null = null;

  constructor(
    private readonly sessionId: string,
    private readonly onSnapshot: (s: Snapshot) => void,
    private readonly onStatus: (s: CookStatus) => void,
    private readonly make: (url: string) => WebSocket = (u) => new WebSocket(u),
  ) {}

  connect(): void {
    this.stopped = false;
    this.onStatus(this.attempt ? "reconnecting" : "connecting");
    const ws = this.make(wsUrl(`/ws/cook/${encodeURIComponent(this.sessionId)}`));
    this.ws = ws;
    ws.onopen = () => {
      this.attempt = 0;
      this.onStatus("open");
    };
    ws.onmessage = (ev) => {
      try {
        const m = JSON.parse(String(ev.data)) as { type: string; code?: string };
        if (m.type === "snapshot") this.onSnapshot(m as Snapshot);
        else if (m.type === "error" && m.code === "not_found") {
          this.stopped = true;
          this.onStatus("not_found");
        }
      } catch {
        /* ignore malformed frames */
      }
    };
    ws.onclose = () => {
      if (this.stopped) return;
      this.attempt += 1;
      this.onStatus("reconnecting");
      this.timer = setTimeout(() => this.connect(), Math.min(8000, 500 * 2 ** this.attempt));
    };
  }

  /** Back from a hidden tab or a locked screen: reconnect now if the socket died, else ask
   * for a fresh snapshot (the server is the source of truth for every timer). */
  resync(): void {
    if (this.stopped) return;
    if (this.ws?.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify({ type: "sync" }));
      return;
    }
    if (this.ws?.readyState === WebSocket.CONNECTING) return;
    if (this.timer) clearTimeout(this.timer);
    this.connect();
  }

  /** A button command: next, repeat, pause, resume, done… */
  command(text: string): boolean {
    if (this.ws?.readyState !== WebSocket.OPEN) return false;
    this.ws.send(JSON.stringify({ type: "command", text }));
    return true;
  }

  close(): void {
    this.stopped = true;
    if (this.timer) clearTimeout(this.timer);
    this.ws?.close();
    this.onStatus("closed");
  }
}
