/** Voice debug page. Not the final UI: it shows the raw pipeline state. */
import { MicCapture } from "./voice/capture";
import { VoiceConnection } from "./voice/connection";
import { VoiceError } from "./voice/errors";
import { FLAG_LAST, type ServerMessage } from "./voice/protocol";
import { TtsPlayer } from "./voice/player";

const $ = <T extends HTMLElement>(id: string): T => document.getElementById(id) as T;

/** State exposed for browser tests (Playwright reads window.__voiceDebug). */
const debugState = {
  conn: "idle",
  sessionId: null as string | null,
  turn: "",
  serverDbfs: -120,
  localDbfs: -120,
  framesSent: 0,
  transcripts: [] as string[],
  intents: [] as string[],
  spoken: [] as string[],
  playback: [] as string[],
  metrics: {} as Record<string, number>,
  error: "",
  selftest: null as unknown,
};
(window as unknown as { __voiceDebug: typeof debugState }).__voiceDebug = debugState;

const params = new URLSearchParams(location.search);
const wsUrl = `${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws/voice${params.get("recipe") ? `?recipe=${encodeURIComponent(params.get("recipe") as string)}` : ""}`;

let capture: MicCapture | null = null;
let player: TtsPlayer | null = null;
let halfDuplex = false;

// Mic errors and connection errors are tracked separately so a reconnect never hides a mic error.
let micError = "";
let connError = "";

function renderError(): void {
  const msg = [micError, connError].filter(Boolean).join(" ");
  debugState.error = msg;
  const el = $("error");
  el.textContent = msg;
  el.style.display = msg ? "block" : "none";
}

function showMicError(msg: string): void {
  micError = msg;
  renderError();
}

function showConnError(msg: string): void {
  connError = msg;
  renderError();
}

function badge(el: HTMLElement, text: string, cls: "ok" | "warn" | "bad" | ""): void {
  el.textContent = text;
  el.className = `badge ${cls}`;
}

function meter(id: string, db: number): void {
  const pct = Math.max(0, Math.min(100, ((db + 60) / 60) * 100));
  $(`meter-${id}`).style.width = `${pct}%`;
  $(`db-${id}`).textContent = `${db.toFixed(0)} dB`;
}

function addLog(id: string, text: string): void {
  const li = document.createElement("li");
  li.textContent = text;
  const ul = $(id);
  ul.prepend(li);
  while (ul.children.length > 50) ul.lastChild?.remove();
}

function setLatency(name: string, ms: number): void {
  debugState.metrics[name] = ms;
  const body = $("latency").querySelector("tbody") as HTMLTableSectionElement;
  body.innerHTML = Object.entries(debugState.metrics)
    .map(([k, v]) => `<tr><td>${k}</td><td>${v.toFixed(0)} ms</td></tr>`)
    .join("");
}

const conn = new VoiceConnection(
  wsUrl,
  {
    state: (s) => {
      debugState.conn = s;
      badge($("conn"), s, s === "open" ? "ok" : s === "reconnecting" ? "warn" : "");
      if (s === "reconnecting") showConnError("Lost connection to the assistant. Reconnecting…");
      if (s === "open") showConnError("");
    },
    welcome: (sid, resumed) => {
      debugState.sessionId = sid;
      $("session").textContent = `session ${sid}${resumed ? " (resumed)" : ""}`;
      sessionStorage.setItem("voiceSession", sid);
    },
    tts: (f) => player?.chunk(f, (f.flags & FLAG_LAST) !== 0),
    message: (m) => onServer(m),
  },
  undefined,
  undefined,
  undefined,
  sessionStorage.getItem("voiceSession"),
);

function onServer(m: ServerMessage): void {
  switch (m.type) {
    case "level":
      debugState.serverDbfs = m.dbfs;
      meter("server", m.dbfs);
      break;
    case "vad":
      badge($("vad"), m.speaking ? "speech" : "silent", m.speaking ? "ok" : "");
      break;
    case "state":
      debugState.turn = m.turn;
      halfDuplex = m.duplex === "half";
      badge($("turn"), m.turn.replace("_", " "), m.turn === "assistant_speaking" ? "warn" : "ok");
      break;
    case "transcript":
      debugState.transcripts.push(m.text);
      addLog("transcripts", `🗣 “${m.text}” (${(m.confidence * 100).toFixed(0)}%, STT ${m.stt_ms} ms)`);
      break;
    case "intent":
      debugState.intents.push(m.intent);
      addLog("transcripts", `→ ${m.intent}${m.slot ? ` [${m.slot}]` : ""} via ${m.layer} ${m.accepted ? "✓" : `✗ ${m.reason}`}`);
      break;
    case "speak":
      if (m.sentence === 0) debugState.spoken.push(m.text);
      player?.begin(m.utt_id, m.sample_rate);
      addLog("speech", `🔊 ${m.priority}: ${m.text}`);
      break;
    case "stop_audio":
      player?.stop(m.utt_ids);
      break;
    case "volume":
      if (player) player.volume = m.gain;
      break;
    case "step":
      $("step").textContent = `Step ${m.order}/${m.total}: ${m.text}`;
      break;
    case "metrics":
      setLatency(m.name, m.ms);
      break;
    case "selftest":
      debugState.selftest = m;
      $("selftest-result").textContent = String(m.message ?? "");
      break;
    case "error":
      showConnError(`${m.code}: ${m.message}`);
      break;
  }
}

async function start(): Promise<void> {
  showMicError("");
  ($("start") as HTMLButtonElement).disabled = true;
  try {
    const ctx = new AudioContext();
    player = new TtsPlayer(ctx, (event, uttId) => {
      debugState.playback.push(`${event}:${uttId}`);
      conn.send({ type: "playback", event, utt_id: uttId, t: performance.now() });
      if (capture && halfDuplex) capture.muted = player?.playing ?? false;
    });
    capture = new MicCapture({
      frame: (samples, ms, level) => {
        debugState.localDbfs = level;
        meter("local", level);
        conn.sendAudio(samples, ms, capture?.muted ?? false);
        debugState.framesSent = conn.framesSent;
      },
      lost: (err) => showMicError(err.message),
    });
    // Mic first: no point connecting if the microphone can't be opened.
    const info = await capture.start(ctx);
    conn.connect();
    $("device").textContent = `${info.label || "microphone"} · ${info.deviceRate} Hz · AEC ${info.echoCancellation} · NS ${info.noiseSuppression} · AGC ${info.autoGainControl}`;
    ($("stop") as HTMLButtonElement).disabled = false;
    ($("selftest") as HTMLButtonElement).disabled = false;
  } catch (e) {
    showMicError(e instanceof VoiceError ? e.message : String(e));
    ($("start") as HTMLButtonElement).disabled = false;
  }
}

$("start").addEventListener("click", () => void start());
$("stop").addEventListener("click", () => {
  capture?.stop();
  conn.close();
  ($("start") as HTMLButtonElement).disabled = false;
  ($("stop") as HTMLButtonElement).disabled = true;
});
$("send").addEventListener("click", () => {
  const input = $("text") as HTMLInputElement;
  if (input.value.trim()) conn.send({ type: "text", text: input.value.trim() });
  input.value = "";
});
$("text").addEventListener("keydown", (e) => {
  if (e.key === "Enter") $("send").click();
});
document.querySelectorAll<HTMLInputElement>('input[name="duplex"]').forEach((r) =>
  r.addEventListener("change", () => conn.send({ type: "settings", duplex: r.value as "full" | "half" })),
);
$("ptt-mode").addEventListener("change", (e) => {
  const on = (e.target as HTMLInputElement).checked;
  ($("ptt") as HTMLButtonElement).disabled = !on;
  conn.send({ type: "settings", ptt: on });
});
const ptt = $("ptt");
ptt.addEventListener("pointerdown", () => conn.send({ type: "ptt", pressed: true }));
ptt.addEventListener("pointerup", () => conn.send({ type: "ptt", pressed: false }));
ptt.addEventListener("pointerleave", () => conn.send({ type: "ptt", pressed: false }));
$("selftest").addEventListener("click", () => conn.send({ type: "selftest", action: "start" }));
setInterval(() => {
  $("rtt").textContent = conn.rttMs === null ? "—" : conn.rttMs.toFixed(0);
  $("frames").textContent = String(conn.framesSent);
}, 500);

if (params.has("autostart")) void start();
