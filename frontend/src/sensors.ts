// Sensor dashboard: renders /ws/sensors snapshots (backend/app/dashboard/feed.py).
import { Series, drawSeries, fmt } from "./sensors/chart";

interface Snapshot {
  type: "snapshot";
  t: number;
  weight: Record<string, number | boolean | null>;
  markers: { ids?: number[]; presented?: number | null };
  mixing: Record<string, number | boolean | null>;
  camera_ok: boolean;
  engine: Record<string, string | number | boolean | null>;
  speech: { t: number; text: string; priority: string }[];
  series: { weight: [number, number | null, number | null][]; mixing: [number, number, number][] };
}
type Msg = Snapshot | { type: "preview"; jpeg: string } | { type: "hello"; mode: string } | { type: "ended" };

const $ = (id: string) => document.getElementById(id) as HTMLElement;
const gross = new Series(120), net = new Series(120), uni = new Series(120), flow = new Series(120);
let target: number | null = null;
let ws: WebSocket | null = null;

function pill(id: string, ok: boolean, yes: string, no: string): void {
  const el = $(id);
  el.textContent = ok ? yes : no;
  el.className = "pill " + (ok ? "good" : "bad");
}

function render(s: Snapshot): void {
  const w = s.weight;
  for (const [t, g, n] of s.series.weight) { gross.push(t, g); net.push(t, n); }
  for (const [t, u, f] of s.series.mixing) { uni.push(t, u); flow.push(t, f); }
  target = (w.target as number | null) ?? null;
  $("net").textContent = fmt(w.net as number | null);
  $("filtered").textContent = fmt(w.filtered as number | null);
  $("raw").textContent = fmt(w.raw_g as number | null);
  $("rate").textContent = w.rate != null ? `${fmt(w.rate as number)} g/s` : "–";
  $("eta").textContent = w.eta != null ? `${fmt(w.eta as number)} s` : "–";
  $("target-label").textContent = target != null ? `of ${fmt(target)} g` : "";
  const bar = $("bar");
  const frac = target ? Math.max(0, (w.net as number) / target) : 0;
  (bar.firstElementChild as HTMLElement).style.width = `${Math.min(100, frac * 100)}%`;
  bar.classList.toggle("over", frac > 1.03);
  pill("stable", Boolean(w.stable), "stable", "moving");
  pill("scale-conn", w.connected !== false, "scale ok", "scale lost");
  drawSeries($("wchart") as HTMLCanvasElement, [gross, net], ["#8a8f98", "#2f6fb3"], target);

  $("markers").textContent = (s.markers.ids ?? []).join(", ") || "none";
  $("presented").textContent = s.markers.presented != null ? `#${s.markers.presented}` : "–";
  pill("cam", s.camera_ok, "camera ok", "camera lost");

  const m = s.mixing;
  $("uni").textContent = fmt(m.uniformity as number | null, 3);
  $("flow").textContent = fmt(m.flow as number | null, 2);
  $("base").textContent = fmt(m.baseline as number | null, 3);
  $("slope").textContent = fmt(m.rel_slope as number | null, 4);
  pill("plateau", Boolean(m.plateau), m.done ? "done" : "plateau", m.started ? "mixing" : "idle");
  drawSeries($("mchart") as HTMLCanvasElement, [uni, flow], ["#2f6fb3", "#d9822b"], null, true);

  const e = s.engine;
  $("step").textContent = e.step ? `Step ${e.step}/${e.steps} · ${e.status}` : "–";
  $("steptext").textContent = String(e.step_text ?? "");
  $("wphase").textContent = String(e.weight_phase ?? "–");
  $("mphase").textContent = String(e.mix_phase ?? "–");
  $("hold").textContent = String(e.hold ?? "–");
  $("speech").innerHTML = s.speech.slice().reverse()
    .map((x) => `<li><small>${x.t.toFixed(1)}s ${x.priority.toLowerCase()}</small>${escape(x.text)}</li>`).join("");
  $("status").textContent = `t = ${s.t.toFixed(1)} s`;
  document.body.dataset.updates = String(Number(document.body.dataset.updates ?? 0) + 1);
}

function escape(s: string): string {
  return s.replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c] as string);
}

function connect(): void {
  const params = new URLSearchParams(location.search);
  const proto = location.protocol === "https:" ? "wss" : "ws";
  ws = new WebSocket(`${proto}://${location.host}/ws/sensors?${params.toString()}`);
  ws.onmessage = (ev) => {
    const m = JSON.parse(ev.data as string) as Msg;
    if (m.type === "snapshot") render(m);
    else if (m.type === "preview") ($("preview") as HTMLImageElement).src = `data:image/jpeg;base64,${m.jpeg}`;
    else if (m.type === "hello") {
      $("controls").style.display = m.mode === "live" ? "block" : "none";
      $("status").textContent = `${m.mode} mode`;
    } else if (m.type === "ended") $("status").textContent = "session ended";
  };
  ws.onclose = () => { $("status").textContent += " · disconnected"; };
}

document.querySelectorAll<HTMLButtonElement>("#controls button").forEach((b) => {
  b.onclick = () => ws?.send(JSON.stringify({ type: "command", text: b.dataset.c }));
});
connect();
