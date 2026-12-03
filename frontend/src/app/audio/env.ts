// The audio check's browser implementation: the same capture, connection and player the live
// cooking screen uses, on the app's shared AudioContext.
import { MicCapture } from "../../voice/capture";
import { VoiceConnection } from "../../voice/connection";
import { TtsPlayer } from "../../voice/player";
import { FLAG_LAST, FrameKind, type ClientMessage, type Frame, type ServerMessage } from "../../voice/protocol";
import { wsUrl } from "../live/cookSocket";
import type { CheckEnv, ServerMsg, VoiceStatus } from "./check";
import { audioContext, audioState, unlockAudio } from "./context";

export function realEnv(askHeard: () => Promise<boolean>): CheckEnv {
  return {
    secure: () => window.isSecureContext,
    unlockAudio,
    audioState,
    async openMic(frame) {
      const cap = new MicCapture({ frame: (samples, ms, level) => frame(samples, ms, level), lost: () => {} });
      const info = await cap.start(audioContext());
      return { label: info.label, deviceRate: info.deviceRate, stop: () => cap.stop() };
    },
    connect(ev) {
      const conn = new VoiceConnection(wsUrl("/ws/voice?recipe=pancakes"), {
        state: ev.state,
        welcome: () => ev.welcome(),
        message: (m: ServerMessage) => ev.message(m as unknown as ServerMsg),
        tts: (f: Frame) => ev.tts({ ref: f.ref, samples: f.samples }, (f.flags & FLAG_LAST) !== 0),
      });
      conn.connect();
      return {
        send: (msg) => void conn.send(msg as unknown as ClientMessage),
        sendAudio: (samples, ms) => void conn.sendAudio(samples, ms, false),
        close: () => conn.close(),
      };
    },
    async voiceStatus() {
      try {
        const r = await fetch("/api/voice/status");
        return r.ok ? ((await r.json()) as VoiceStatus) : null;
      } catch {
        return null;
      }
    },
    player(report) {
      const p = new TtsPlayer(audioContext(), report);
      return {
        begin: (id, rate) => p.begin(id, rate),
        chunk: (c, last) => p.chunk({ kind: FrameKind.TtsPcm, flags: last ? FLAG_LAST : 0, seq: 0, ref: c.ref, samples: c.samples }, last),
      };
    },
    askHeard,
    now: () => performance.now(),
    sleep: (ms) => new Promise((r) => setTimeout(r, ms)),
  };
}

/** A short beep straight from this device (no server): separates speaker problems from voice ones. */
export async function playTestTone(): Promise<boolean> {
  const ok = await unlockAudio();
  const c = audioContext();
  const o = c.createOscillator();
  const g = c.createGain();
  o.frequency.value = 660;
  g.gain.setValueAtTime(0.0001, c.currentTime);
  g.gain.exponentialRampToValueAtTime(0.3, c.currentTime + 0.05);
  g.gain.exponentialRampToValueAtTime(0.0001, c.currentTime + 0.7);
  o.connect(g).connect(c.destination);
  o.start();
  o.stop(c.currentTime + 0.75);
  return ok;
}
