// The audio check: runs each part of the voice path in order and says which one fails and why.
//
//   1. Microphone permission  2. Microphone level  3. Voice server connection (WebSocket)
//   4. Voice models on the server  5. Speech recognition (STT)  6. The assistant's voice (TTS)
//   7. Playback through this device's speaker
//
// Everything that touches the browser or the network goes through `CheckEnv`, so the logic is
// unit-tested with fakes; `realEnv()` (env.ts) is the browser implementation.

export type StepId = "permission" | "level" | "websocket" | "server" | "stt" | "tts" | "playback";
export type StepStatus = "waiting" | "running" | "pass" | "fail" | "skip";

export interface StepState {
  id: StepId;
  label: string;
  status: StepStatus;
  detail: string;
  fix: string;
  /** What the user should do right now (shown while running). */
  prompt?: string;
}

export const STEP_LABELS: Record<StepId, string> = {
  permission: "Microphone permission",
  level: "Microphone level",
  websocket: "Connection to the voice server",
  server: "Voice models on the server",
  stt: "Speech recognition",
  tts: "The assistant's voice",
  playback: "Playback on this device",
};

export interface ServerMsg {
  type: string;
  [k: string]: unknown;
}

export interface TtsChunk {
  ref: number;
  samples: Int16Array;
}

export interface VoiceStatus {
  stt: { ok: boolean; detail: string; fix: string; provider: string };
  tts: { ok: boolean; detail: string; fix: string; provider: string };
}

export interface MicHandle {
  label: string;
  deviceRate: number;
  stop(): void;
}

export interface ConnHandle {
  send(msg: Record<string, unknown>): void;
  sendAudio(samples: Int16Array, ms: number): void;
  close(): void;
}

export type PlaybackEvent = "started" | "ended" | "interrupted";

export interface PlayerHandle {
  begin(uttId: number, sampleRate: number): void;
  chunk(c: TtsChunk, last: boolean): void;
}

export interface CheckEnv {
  secure(): boolean;
  /** Resume the shared AudioContext (we are inside the Start button's click). */
  unlockAudio(): Promise<boolean>;
  audioState(): string;
  openMic(frame: (samples: Int16Array, ms: number, dbfs: number) => void): Promise<MicHandle>;
  connect(ev: {
    state: (s: string) => void;
    welcome: () => void;
    message: (m: ServerMsg) => void;
    tts: (c: TtsChunk, last: boolean) => void;
  }): ConnHandle;
  voiceStatus(): Promise<VoiceStatus | null>;
  player(report: (e: PlaybackEvent, uttId: number) => void): PlayerHandle;
  /** Ask the user whether they heard the assistant (resolves with their answer). */
  askHeard(): Promise<boolean>;
  now(): number;
  sleep(ms: number): Promise<void>;
}

export interface CheckOptions {
  levelMs: number;
  welcomeMs: number;
  sttMs: number;
  ttsMs: number;
  playbackMs: number;
}

export const DEFAULT_OPTIONS: CheckOptions = { levelMs: 8000, welcomeMs: 6000, sttMs: 12000, ttsMs: 20000, playbackMs: 25000 };

/** Peak level that counts as "the microphone hears something" (dBFS). */
export const HEARD_DBFS = -45;
/** Below this the input is effectively digital silence (muted or wrong device). */
export const SILENT_DBFS = -85;

export const MIC_FIXES: Record<string, string> = {
  insecure_context:
    "Browsers only allow the microphone on https:// or on http://localhost. On a phone or another computer, open the app through HTTPS (a tunnel or a local certificate; see docs/dev_https.md).",
  permission_denied:
    "Allow the microphone for this site: click the icon left of the address (or Settings → Safari → Microphone on iPhone), then press Run again.",
  no_device: "Plug in a microphone, or check that one is enabled in your system sound settings.",
  device_busy: "Close other apps or tabs that use the microphone (video calls, recorders), then press Run again.",
  unsupported: "Use a recent Chrome, Edge, Firefox or Safari.",
};

export const PLAYBACK_TIPS =
  "Turn the volume up and check the output device (speakers, headphones, Bluetooth). On iPhone, flip the Ring/Silent switch to Ring: web audio is muted in silent mode. Then press Run again.";

function steps(): StepState[] {
  return (Object.keys(STEP_LABELS) as StepId[]).map((id) => ({ id, label: STEP_LABELS[id], status: "waiting", detail: "", fix: "" }));
}

/** Run the whole check, reporting progress through `update`. Returns the final steps. */
export async function runAudioCheck(env: CheckEnv, update: (s: StepState[]) => void, opts: CheckOptions = DEFAULT_OPTIONS): Promise<StepState[]> {
  const s = steps();
  const get = (id: StepId) => s.find((x) => x.id === id)!;
  const set = (id: StepId, patch: Partial<StepState>) => {
    Object.assign(get(id), patch);
    update(s.map((x) => ({ ...x })));
  };
  const skipRest = (from: StepId, why: string) => {
    let after = false;
    for (const x of s) {
      if (x.id === from) after = true;
      else if (after && x.status === "waiting") Object.assign(x, { status: "skip", detail: why });
    }
    update(s.map((x) => ({ ...x })));
  };

  let mic: MicHandle | null = null;
  let conn: ConnHandle | null = null;
  let peak = -Infinity;
  let welcomed = false;
  let connState = "idle";
  const msgs: ServerMsg[] = [];
  let ttsBytes = 0;
  const events: PlaybackEvent[] = [];

  const player = env.player((e) => events.push(e));
  const until = async (cond: () => boolean, ms: number) => {
    const end = env.now() + ms;
    while (!cond() && env.now() < end) await env.sleep(50);
    return cond();
  };
  const serverError = (code: string) => msgs.find((m) => m.type === "error" && m.code === code);

  try {
    // 1. Permission (and the AudioContext, which the browser only starts after a tap).
    set("permission", { status: "running" });
    if (!env.secure()) {
      set("permission", { status: "fail", detail: "This page isn't in a secure context (not https:// and not localhost), so the browser blocks the microphone.", fix: MIC_FIXES.insecure_context! });
      skipRest("permission", "Skipped: needs the microphone.");
      return s;
    }
    const unlocked = await env.unlockAudio();
    try {
      mic = await env.openMic((samples, ms, dbfs) => {
        peak = Math.max(peak, dbfs);
        if (welcomed) conn?.sendAudio(samples, ms);
      });
    } catch (e) {
      const code = (e as { code?: string }).code ?? "unknown";
      set("permission", { status: "fail", detail: e instanceof Error ? e.message : String(e), fix: MIC_FIXES[code] ?? "Reload the page and press Run again." });
      skipRest("permission", "Skipped: needs the microphone.");
      return s;
    }
    if (!unlocked || env.audioState() !== "running") {
      set("permission", { status: "fail", detail: `Microphone allowed (${mic.label || "default input"}), but the browser kept audio switched off (audio context: ${env.audioState()}).`, fix: "Press Run again (browsers only turn audio on after a tap). If it keeps failing, reload the page." });
      skipRest("permission", "Skipped: audio is switched off in this tab.");
      return s;
    }
    set("permission", { status: "pass", detail: `Allowed: ${mic.label || "default input"} at ${mic.deviceRate} Hz.` });

    // 2. Level.
    peak = -Infinity;
    set("level", { status: "running", prompt: "Say something, for example “hello, testing”." });
    const heard = await until(() => peak > HEARD_DBFS, opts.levelMs);
    const p = Number.isFinite(peak) ? Math.round(peak) : -100;
    if (heard) set("level", { status: "pass", prompt: undefined, detail: `Heard you (peak ${p} dBFS).` });
    else if (p <= SILENT_DBFS) set("level", { status: "fail", prompt: undefined, detail: `The microphone sends silence (peak ${p} dBFS).`, fix: "It's probably muted (a mute switch or key, or system settings) or the wrong input is selected. Pick the right microphone in your system or browser settings, then press Run again." });
    else set("level", { status: "fail", prompt: undefined, detail: `Too quiet (peak ${p} dBFS; speech is usually above ${HEARD_DBFS}).`, fix: "Move closer, raise the input volume in system settings, or use another microphone." });

    // 3. WebSocket.
    set("websocket", { status: "running" });
    conn = env.connect({
      state: (st) => (connState = st),
      welcome: () => (welcomed = true),
      message: (m) => {
        msgs.push(m);
        if (m.type === "speak" && typeof m.utt_id === "number") player.begin(m.utt_id, Number(m.sample_rate) || 22050);
      },
      tts: (c, last) => {
        ttsBytes += c.samples.length * 2;
        player.chunk(c, last);
      },
    });
    if (!(await until(() => welcomed, opts.welcomeMs))) {
      const err = msgs.find((m) => m.type === "error");
      set("websocket", {
        status: "fail",
        detail: err ? `The server refused the session: ${String(err.message ?? err.code)}` : connState === "open" ? "Connected, but the server never answered the hello." : `Couldn't open the WebSocket to /ws/voice (state: ${connState}).`,
        fix: "Check that the backend is running and reachable from this device. Proxies and some tunnels block WebSockets; with make dev, open the app on port 5173 so Vite forwards /ws.",
      });
      skipRest("websocket", "Skipped: needs the voice server.");
      return s;
    }
    set("websocket", { status: "pass", detail: "Connected to /ws/voice." });

    // 4. Models on the server.
    set("server", { status: "running" });
    const vs = await env.voiceStatus();
    if (!vs) set("server", { status: "fail", detail: "Couldn't read /api/voice/status.", fix: "Restart the backend (it may be older than this page)." });
    else if (vs.stt.ok && vs.tts.ok) set("server", { status: "pass", detail: `${vs.stt.detail} ${vs.tts.detail}` });
    else set("server", { status: "fail", detail: [vs.stt, vs.tts].filter((c) => !c.ok).map((c) => c.detail).join(" "), fix: (vs.stt.ok ? vs.tts.fix : vs.stt.fix) || "" });

    // 5. STT: the mic frames have been streaming since the welcome.
    if (vs && !vs.stt.ok) set("stt", { status: "skip", detail: "Skipped: the speech recognition model is missing (step 4)." });
    else {
      const before = msgs.length;
      peak = -Infinity;
      set("stt", { status: "running", prompt: "Say: “What's next?”" });
      const got = await until(() => msgs.slice(before).some((m) => (m.type === "transcript" && String(m.text ?? "").trim() !== "") || (m.type === "error" && m.code === "stt_failed")), opts.sttMs);
      const fail = serverError("stt_failed");
      const tr = msgs.slice(before).find((m) => m.type === "transcript" && String(m.text ?? "").trim() !== "");
      if (fail) set("stt", { status: "fail", prompt: undefined, detail: String(fail.message), fix: "Fix the server problem above, then press Run again." });
      else if (got && tr) set("stt", { status: "pass", prompt: undefined, detail: `Heard: “${String(tr.text).trim()}”` });
      else {
        const pk = Number.isFinite(peak) ? Math.round(peak) : -100;
        set("stt", {
          status: "fail", prompt: undefined,
          detail: pk > HEARD_DBFS ? `The server got your audio (peak ${pk} dBFS) but recognized no words.` : `No speech reached the server (peak ${pk} dBFS during this step).`,
          fix: pk > HEARD_DBFS ? "Speak a short phrase clearly, closer to the microphone. Background noise and music make recognition fail." : "Speak while the step says so. If step 2 failed, fix the microphone first.",
        });
      }
    }

    // 6. TTS: ask for a spoken reply.
    if (vs && !vs.tts.ok) {
      set("tts", { status: "skip", detail: "Skipped: the assistant's voice is missing (step 4)." });
      set("playback", { status: "skip", detail: "Skipped: nothing to play without the assistant's voice." });
      return s;
    }
    set("tts", { status: "running" });
    const beforeTts = ttsBytes;
    conn.send({ type: "text", text: "repeat" });
    await until(() => ttsBytes > beforeTts || !!serverError("tts_failed"), opts.ttsMs);
    const tfail = serverError("tts_failed");
    if (tfail) {
      set("tts", { status: "fail", detail: String(tfail.message), fix: "Fix the server problem, then press Run again." });
      set("playback", { status: "skip", detail: "Skipped: nothing to play." });
      return s;
    }
    if (ttsBytes <= beforeTts) {
      set("tts", { status: "fail", detail: "The server sent no speech audio for a typed command.", fix: "Run `make audio-check` on the computer running the app; it tests the voice directly." });
      set("playback", { status: "skip", detail: "Skipped: nothing to play." });
      return s;
    }

    // 7. Playback: the player must actually start, and the person must hear it.
    set("playback", { status: "running", prompt: "Listen: the assistant is reading the current step." });
    await until(() => events.includes("ended") || events.includes("interrupted"), opts.playbackMs);
    set("tts", { status: "pass", detail: `Received ${Math.round(ttsBytes / 1024)} KB of speech.` });
    if (env.audioState() !== "running") {
      set("playback", { status: "fail", prompt: undefined, detail: `Audio is switched off in this tab (audio context: ${env.audioState()}), so nothing could play.`, fix: "Press Run again: browsers only turn sound on after a tap." });
      return s;
    }
    if (!events.includes("started")) {
      set("playback", { status: "fail", prompt: undefined, detail: "The speech arrived but never started playing.", fix: "Reload the page and press Run again. If it persists, try another browser." });
      return s;
    }
    set("playback", { status: "running", prompt: "Did you hear the assistant speak?" });
    const yes = await env.askHeard();
    set("playback", yes
      ? { status: "pass", prompt: undefined, detail: "Played and heard." }
      : { status: "fail", prompt: undefined, detail: "The audio played in the browser, but you didn't hear it.", fix: PLAYBACK_TIPS });
    return s;
  } finally {
    mic?.stop();
    conn?.close();
  }
}

/** The first failing step, if any (for the summary line). */
export function firstFailure(s: StepState[]): StepState | undefined {
  return s.find((x) => x.status === "fail");
}
