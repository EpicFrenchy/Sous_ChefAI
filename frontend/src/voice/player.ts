/**
 * TTS playback. Audio arrives as TTS_PCM chunks tagged with an utterance id. Chunks are
 * scheduled gaplessly. The player reports `started` when the first chunk actually begins
 * playing, `ended` after the last chunk finishes, and `interrupted` when stopped early. The
 * backend's turn-taking relies on these reports, so they follow the speaker, not the network.
 */
import type { Frame } from "./protocol";

export type PlaybackEvent = "started" | "ended" | "interrupted";

interface Utterance {
  id: number;
  rate: number;
  sources: AudioBufferSourceNode[];
  endTime: number;
  started: boolean;
  gotLast: boolean;
  done: boolean;
  timers: number[];
}

export class TtsPlayer {
  private readonly gain: GainNode;
  private readonly utts = new Map<number, Utterance>();
  private nextTime = 0;

  constructor(
    private readonly ctx: AudioContext,
    private readonly report: (event: PlaybackEvent, uttId: number) => void,
  ) {
    this.gain = ctx.createGain();
    this.gain.connect(ctx.destination);
  }

  set volume(v: number) {
    this.gain.gain.value = v;
  }

  /** Announce an utterance (from the `speak` message) before its audio. */
  begin(uttId: number, sampleRate: number): void {
    if (!this.utts.has(uttId)) {
      this.utts.set(uttId, { id: uttId, rate: sampleRate, sources: [], endTime: 0, started: false, gotLast: false, done: false, timers: [] });
    }
  }

  /** A TTS_PCM chunk. */
  chunk(frame: Frame, last: boolean): void {
    const u = this.utts.get(frame.ref);
    if (!u || u.done) return;
    if (frame.samples.length > 0) {
      const buf = this.ctx.createBuffer(1, frame.samples.length, u.rate);
      const ch = buf.getChannelData(0);
      for (let i = 0; i < frame.samples.length; i++) ch[i] = (frame.samples[i] as number) / 32768;
      const src = this.ctx.createBufferSource();
      src.buffer = buf;
      src.connect(this.gain);
      const start = Math.max(this.ctx.currentTime + 0.02, this.nextTime);
      src.start(start);
      u.sources.push(src);
      u.endTime = start + buf.duration;
      this.nextTime = u.endTime;
      if (!u.started) {
        u.started = true;
        u.timers.push(window.setTimeout(() => this.reportStarted(u), (start - this.ctx.currentTime) * 1000));
      }
    }
    if (last) {
      u.gotLast = true;
      const ms = Math.max(0, (u.endTime - this.ctx.currentTime) * 1000);
      u.timers.push(window.setTimeout(() => this.finish(u, "ended"), ms));
    }
  }

  /** "started" only once sound is really coming out: a suspended AudioContext (no user tap
   * yet) keeps its clock at zero and plays nothing, and must not be reported as speaking. */
  private reportStarted(u: Utterance): void {
    if (u.done) return;
    if (this.ctx.state === "running") {
      this.report("started", u.id);
      return;
    }
    const once = () => {
      if (this.ctx.state !== "running") return;
      this.ctx.removeEventListener("statechange", once);
      if (!u.done) this.report("started", u.id);
    };
    this.ctx.addEventListener("statechange", once);
  }

  /** Stop some or all utterances now. */
  stop(uttIds: number[] | null): void {
    for (const u of [...this.utts.values()]) {
      if (uttIds === null || uttIds.includes(u.id)) this.finish(u, "interrupted");
    }
    if (uttIds === null) this.nextTime = 0;
  }

  get playing(): boolean {
    return [...this.utts.values()].some((u) => u.started && !u.done);
  }

  private finish(u: Utterance, event: PlaybackEvent): void {
    if (u.done) return;
    u.done = true;
    u.timers.forEach((t) => window.clearTimeout(t));
    if (event === "interrupted") {
      u.sources.forEach((s) => {
        try {
          s.stop();
        } catch {
          /* already stopped */
        }
      });
      this.nextTime = Math.min(this.nextTime, this.ctx.currentTime);
    }
    if (u.started || event === "ended") this.report(event, u.id);
    this.utts.delete(u.id);
  }
}
