/**
 * Microphone capture: getUserMedia with the browser's echo cancellation, noise suppression and
 * auto gain control, an AudioWorklet tap, streaming resampling to 16 kHz, and 20 ms framing.
 */
import { VoiceError, classifyMediaError } from "./errors";
import { Framer, dbfs } from "./framer";
import { FRAME_SAMPLES, MIC_SAMPLE_RATE } from "./protocol";
import { StreamingResampler } from "./resampler";

export interface CaptureCallbacks {
  /** One 320-sample frame at 16 kHz and its capture time (performance.now() ms). */
  frame: (samples: Int16Array, captureMs: number, levelDbfs: number) => void;
  /** Device lost after starting (track ended). */
  lost?: (err: VoiceError) => void;
}

export interface CaptureInfo {
  deviceRate: number;
  echoCancellation: boolean | undefined;
  noiseSuppression: boolean | undefined;
  autoGainControl: boolean | undefined;
  label: string;
}

export const AUDIO_CONSTRAINTS: MediaTrackConstraints = {
  echoCancellation: true,
  noiseSuppression: true,
  autoGainControl: true,
  channelCount: 1,
};

export class MicCapture {
  ctx: AudioContext | null = null;
  private stream: MediaStream | null = null;
  private node: AudioWorkletNode | null = null;
  /** When true, frames are replaced by silence and flagged muted (half-duplex / PTT). */
  muted = false;

  constructor(
    private readonly cb: CaptureCallbacks,
    private readonly workletUrl = "/mic-worklet.js",
  ) {}

  /** Start capture. Must be called from a user gesture (browsers require it for audio). */
  async start(ctx?: AudioContext): Promise<CaptureInfo> {
    if (typeof window !== "undefined" && !window.isSecureContext) throw new VoiceError("insecure_context");
    if (!navigator.mediaDevices?.getUserMedia) throw new VoiceError("unsupported");
    try {
      this.stream = await navigator.mediaDevices.getUserMedia({ audio: AUDIO_CONSTRAINTS, video: false });
    } catch (e) {
      throw new VoiceError(classifyMediaError(e), e);
    }
    const track = this.stream.getAudioTracks()[0];
    if (!track) throw new VoiceError("no_device");
    track.addEventListener("ended", () => this.cb.lost?.(new VoiceError("device_lost")));

    this.ctx = ctx ?? new AudioContext();
    if (!this.ctx.audioWorklet) throw new VoiceError("unsupported");
    await this.ctx.audioWorklet.addModule(this.workletUrl);
    if (this.ctx.state === "suspended") await this.ctx.resume();

    const resampler = new StreamingResampler(this.ctx.sampleRate, MIC_SAMPLE_RATE);
    const framer = new Framer(FRAME_SAMPLES);
    const source = this.ctx.createMediaStreamSource(this.stream);
    this.node = new AudioWorkletNode(this.ctx, "mic-capture", { numberOfInputs: 1, numberOfOutputs: 1, channelCount: 1 });
    this.node.port.onmessage = (ev: MessageEvent<Float32Array>) => {
      const now = performance.now();
      for (const f of framer.push(resampler.process(ev.data))) {
        const level = dbfs(f);
        this.cb.frame(this.muted ? new Int16Array(FRAME_SAMPLES) : f, now, level);
      }
    };
    // Keep the graph pulled without making sound.
    const sink = this.ctx.createGain();
    sink.gain.value = 0;
    source.connect(this.node).connect(sink).connect(this.ctx.destination);

    const s = track.getSettings();
    return {
      deviceRate: this.ctx.sampleRate,
      echoCancellation: s.echoCancellation,
      noiseSuppression: s.noiseSuppression,
      autoGainControl: s.autoGainControl,
      label: track.label,
    };
  }

  stop(): void {
    this.node?.disconnect();
    this.stream?.getTracks().forEach((t) => t.stop());
    this.node = null;
    this.stream = null;
  }
}
