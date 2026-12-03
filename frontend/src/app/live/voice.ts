// The microphone and spoken replies for a cooking session: the existing browser voice module
// (capture → 16 kHz frames → /ws/voice?cook_session=… → TTS playback), joined to the same engine.
import { MicCapture } from "../../voice/capture";
import { VoiceConnection } from "../../voice/connection";
import { TtsPlayer } from "../../voice/player";
import { FLAG_LAST, type ServerMessage } from "../../voice/protocol";
import { audioContext } from "../audio/context";
import { wsUrl } from "./cookSocket";

export type VoiceState = "off" | "starting" | "listening" | "error";

export class LiveVoice {
  private capture: MicCapture | null = null;
  private player: TtsPlayer | null = null;
  private conn: VoiceConnection;
  private ctx: AudioContext | null = null;
  private halfDuplex = false;

  constructor(sessionId: string, private readonly onState: (s: VoiceState, detail?: string) => void,
    private readonly onLevel: (dbfs: number) => void = () => {}) {
    this.conn = new VoiceConnection(wsUrl(`/ws/voice?cook_session=${encodeURIComponent(sessionId)}`), {
      state: (s) => {
        if (s === "open") this.onState("listening");
        if (s === "reconnecting") this.onState("starting", "Reconnecting the microphone…");
      },
      welcome: () => {},
      tts: (f) => this.player?.chunk(f, (f.flags & FLAG_LAST) !== 0),
      message: (m) => this.onMessage(m),
    });
  }

  private onMessage(m: ServerMessage): void {
    if (m.type === "speak") this.player?.begin(m.utt_id, m.sample_rate);
    else if (m.type === "stop_audio") this.player?.stop(m.utt_ids);
    else if (m.type === "volume" && this.player) this.player.volume = m.gain;
    else if (m.type === "state") this.halfDuplex = m.duplex === "half";
    else if (m.type === "error") this.onState("error", m.message);
  }

  async start(): Promise<void> {
    this.onState("starting");
    try {
      this.ctx = audioContext(); // shared, unlocked by the user's first tap (see audio/context.ts)
      this.player = new TtsPlayer(this.ctx, (event, uttId) => {
        this.conn.send({ type: "playback", event, utt_id: uttId, t: performance.now() });
        if (this.capture && this.halfDuplex) this.capture.muted = this.player?.playing ?? false;
      });
      this.capture = new MicCapture({
        frame: (samples, ms, level) => {
          this.onLevel(level);
          this.conn.sendAudio(samples, ms, this.capture?.muted ?? false);
        },
        lost: (err) => this.onState("error", err.message),
      });
      await this.capture.start(this.ctx);
      this.conn.connect();
    } catch (e) {
      this.onState("error", e instanceof Error ? e.message : String(e));
    }
  }

  private stopped = false;

  stop(): void {
    if (this.stopped) return;
    this.stopped = true;
    this.capture?.stop();
    this.conn.close();
    this.onState("off");
  }
}
