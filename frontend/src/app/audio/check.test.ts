import { describe, expect, it } from "vitest";
import { MIC_FIXES, PLAYBACK_TIPS, runAudioCheck, type CheckEnv, type PlaybackEvent, type ServerMsg, type StepState, type TtsChunk, type VoiceStatus } from "./check";

const FAST = { levelMs: 3000, welcomeMs: 3000, sttMs: 3000, ttsMs: 3000, playbackMs: 3000 };
const OK_STATUS: VoiceStatus = {
  stt: { ok: true, detail: "Whisper ok.", fix: "", provider: "whisper" },
  tts: { ok: true, detail: "Voice ok.", fix: "", provider: "piper" },
};

interface Opts {
  secure?: boolean;
  audio?: "running" | "suspended";
  micError?: { code: string; message: string };
  micDbfs?: number;
  welcome?: boolean;
  status?: VoiceStatus | null;
  transcript?: string | null;
  serverErrors?: Partial<Record<"stt" | "tts", string>>;
  ttsAudio?: boolean;
  playerStarts?: boolean;
  heard?: boolean;
}

/** A scripted environment: time is virtual, the "server" answers as told. */
function env(o: Opts = {}) {
  let t = 0;
  const sent: Record<string, unknown>[] = [];
  let audioFrames = 0;
  let onMsg: (m: ServerMsg) => void = () => {};
  let onTts: (c: TtsChunk, last: boolean) => void = () => {};
  let report: (e: PlaybackEvent, id: number) => void = () => {};
  const e: CheckEnv = {
    secure: () => o.secure ?? true,
    unlockAudio: async () => (o.audio ?? "running") === "running",
    audioState: () => o.audio ?? "running",
    async openMic(frame) {
      if (o.micError) throw Object.assign(new Error(o.micError.message), { code: o.micError.code });
      const timer = setInterval(() => frame(new Int16Array(320), t, o.micDbfs ?? -20), 1);
      return { label: "Test mic", deviceRate: 48000, stop: () => clearInterval(timer) };
    },
    connect(ev) {
      onMsg = ev.message;
      onTts = ev.tts;
      ev.state("connecting");
      if (o.welcome !== false) setTimeout(() => {
        ev.state("open");
        ev.welcome();
      }, 0);
      return {
        send(m) {
          sent.push(m);
          if (m.type === "text") setTimeout(() => {
            if (o.serverErrors?.tts) return onMsg({ type: "error", code: "tts_failed", message: o.serverErrors.tts });
            if (o.ttsAudio === false) return;
            onMsg({ type: "speak", utt_id: 7, sample_rate: 22050, text: "Melt the butter." });
            onTts({ ref: 7, samples: new Int16Array(2205) }, true);
          }, 0);
        },
        sendAudio() {
          audioFrames++;
          if (audioFrames === 5) setTimeout(() => {
            if (o.serverErrors?.stt) onMsg({ type: "error", code: "stt_failed", message: o.serverErrors.stt });
            else if (o.transcript !== null) onMsg({ type: "transcript", text: o.transcript ?? "What's next?" });
          }, 0);
        },
        close() {},
      };
    },
    voiceStatus: async () => (o.status === undefined ? OK_STATUS : o.status),
    player(r) {
      report = r;
      return {
        begin() {},
        chunk(_c, last) {
          if (o.playerStarts !== false) setTimeout(() => report("started", 7), 0);
          if (last) setTimeout(() => report("ended", 7), 1);
        },
      };
    },
    askHeard: async () => o.heard ?? true,
    now: () => t,
    sleep: async (ms) => {
      t += ms;
      await new Promise((r) => setTimeout(r, 1));
    },
  };
  return { e, sent };
}

async function run(o: Opts = {}) {
  const updates: StepState[][] = [];
  const { e, sent } = env(o);
  const s = await runAudioCheck(e, (x) => updates.push(x), FAST);
  const by = Object.fromEntries(s.map((x) => [x.id, x]));
  return { s, by, updates, sent };
}

describe("audio check", () => {
  it("passes every step when everything works", async () => {
    const { s, by, sent, updates } = await run();
    expect(s.map((x) => x.status)).toEqual(["pass", "pass", "pass", "pass", "pass", "pass", "pass"]);
    expect(by.stt!.detail).toBe("Heard: “What's next?”");
    expect(sent).toContainEqual({ type: "text", text: "repeat" });
    expect(updates.some((u) => u.find((x) => x.id === "level")?.prompt?.startsWith("Say something"))).toBe(true);
  });

  it("stops at an insecure page with the HTTPS fix", async () => {
    const { by } = await run({ secure: false });
    expect(by.permission!.status).toBe("fail");
    expect(by.permission!.fix).toBe(MIC_FIXES.insecure_context);
    expect(by.playback!.status).toBe("skip");
  });

  it("explains a denied microphone", async () => {
    const { by } = await run({ micError: { code: "permission_denied", message: "Microphone permission was denied." } });
    expect(by.permission!).toMatchObject({ status: "fail", detail: "Microphone permission was denied.", fix: MIC_FIXES.permission_denied });
    expect(by.level!.status).toBe("skip");
  });

  it("catches audio switched off in the tab (suspended AudioContext)", async () => {
    const { by } = await run({ audio: "suspended" });
    expect(by.permission!.status).toBe("fail");
    expect(by.permission!.detail).toContain("audio context: suspended");
    expect(by.permission!.fix).toContain("Run again");
  });

  it("tells a muted microphone from a quiet one", async () => {
    expect((await run({ micDbfs: -95, transcript: null })).by.level!.detail).toContain("sends silence");
    const quiet = await run({ micDbfs: -60, transcript: null });
    expect(quiet.by.level!.detail).toContain("Too quiet");
    expect(quiet.by.stt!.detail).toContain("No speech reached the server");
  });

  it("reports a voice server that never answers", async () => {
    const { by } = await run({ welcome: false });
    expect(by.websocket!.status).toBe("fail");
    expect(by.websocket!.detail).toContain("Couldn't open the WebSocket");
    expect(by.server!.status).toBe("skip");
  });

  it("names missing models and skips what depends on them", async () => {
    const status: VoiceStatus = {
      stt: { ok: false, detail: "Whisper isn't downloaded.", fix: "run `make models`", provider: "whisper" },
      tts: { ok: false, detail: "Voice isn't downloaded.", fix: "run `make models`", provider: "piper" },
    };
    const { by } = await run({ status });
    expect(by.server!).toMatchObject({ status: "fail", fix: "run `make models`" });
    expect(by.server!.detail).toContain("Whisper isn't downloaded. Voice isn't downloaded.");
    expect([by.stt!.status, by.tts!.status, by.playback!.status]).toEqual(["skip", "skip", "skip"]);
  });

  it("shows the server's own STT and TTS errors", async () => {
    const r = await run({ serverErrors: { stt: "Speech recognition failed: out of memory", tts: "The assistant's voice failed: boom" } });
    expect(r.by.stt!).toMatchObject({ status: "fail", detail: "Speech recognition failed: out of memory" });
    expect(r.by.tts!).toMatchObject({ status: "fail", detail: "The assistant's voice failed: boom" });
    expect(r.by.playback!.status).toBe("skip");
  });

  it("fails STT when audio arrives but no words come back", async () => {
    const { by } = await run({ transcript: "" });
    expect(by.stt!.status).toBe("fail");
    expect(by.stt!.detail).toContain("recognized no words");
  });

  it("fails TTS when no speech audio comes back", async () => {
    const { by } = await run({ ttsAudio: false });
    expect(by.tts!.status).toBe("fail");
    expect(by.tts!.fix).toContain("make audio-check");
  });

  it("fails playback when the player never starts, or the person heard nothing", async () => {
    expect((await run({ playerStarts: false })).by.playback!.detail).toContain("never started playing");
    const deaf = await run({ heard: false });
    expect(deaf.by.playback!).toMatchObject({ status: "fail", fix: PLAYBACK_TIPS });
    expect(deaf.by.playback!.fix).toContain("Ring/Silent");
  });
});
