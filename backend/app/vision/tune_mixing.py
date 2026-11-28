"""Tune the mixing heuristic per recipe from labeled videos.

    uv run python -m app.vision.tune_mixing tune [--videos ../data/mixing_videos]
        [--recipe chocolate_chip_cookies --step cream --write]
    uv run python -m app.vision.tune_mixing synth [--out DIR]
    uv run python -m app.vision.tune_mixing serve [--videos DIR] [--port 8765]

Labels: each video ``clip.mp4`` (or .avi/.mov/.webm) has a sidecar ``clip.json`` with
``{"done_s": <seconds when it was truly mixed>}``. ``serve`` opens a local page that plays a
video, plots its features and lets you mark that moment (it writes the sidecar).

``tune`` extracts features once per video (cached in ``clip.features.json``), runs the detector
core for every parameter set in a grid plus a random sample, and scores each by the timing
error of ``MixingDone`` against ``done_s`` (a miss costs twice the time left in the video, plus
10 s). It reports per-video errors for the defaults and the best set, a leave-one-out error
(tune on the other videos, test on the held-out one), and writes
``docs/mixing_tuning_report.md``. ``--write`` stores the best set in the recipe step's
``completion.detector``.

With no labeled videos in the folder it generates synthetic ones (``mixing_synth.py``) and the
report says, prominently, that real tuning has not been done.
"""

from __future__ import annotations

import argparse
import itertools
import json
import random
import re
import statistics
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from app.domain.events import MixingDoneEvent
from app.vision.mixing import MixingCore, MixingParams
from app.vision.mixing_features import FeatureExtractor
from app.vision.mixing_synth import default_specs, write_video

ROOT = Path(__file__).resolve().parents[3]
VIDEOS = ROOT / "data" / "mixing_videos"
REPORT = ROOT / "docs" / "mixing_tuning_report.md"
VIDEO_EXT = (".mp4", ".avi", ".mov", ".webm", ".mkv")
FEATURE_VERSION = 1

GRID: dict[str, list[float]] = {
    "flow_start": [0.4, 0.8, 1.2],
    "window_s": [2.0, 3.0, 5.0],
    "slope_eps": [0.004, 0.008, 0.015, 0.03],
    "min_drop": [0.1, 0.2, 0.3],
    "plateau_hold_s": [1.0, 2.0, 3.0],
}
RANGES: dict[str, tuple[float, float]] = {
    "flow_start": (0.3, 1.5),
    "window_s": (1.5, 6.0),
    "slope_eps": (0.002, 0.04),
    "min_drop": (0.05, 0.45),
    "plateau_hold_s": (0.5, 4.0),
}


@dataclass
class Clip:
    """A labeled video and its features."""

    path: Path
    done_s: float
    duration_s: float
    synthetic: bool
    t: list[float]
    flow: list[float]
    uniformity: list[float]
    brightness: list[float]


def labeled_videos(folder: Path) -> list[Path]:
    """Videos with a ``done_s`` sidecar."""
    out = []
    for p in sorted(folder.glob("**/*")):
        if p.suffix.lower() in VIDEO_EXT and p.with_suffix(".json").exists():
            meta = json.loads(p.with_suffix(".json").read_text())
            if "done_s" in meta:
                out.append(p)
    return out


def extract_features(path: Path, fps: float = 10.0) -> dict[str, Any]:
    """Features for every frame (decimated to ``fps``), cached next to the video."""
    cache = path.with_suffix(".features.json")
    stamp = f"{path.stat().st_mtime_ns}:{FEATURE_VERSION}:{fps}"
    if cache.exists():
        data: dict[str, Any] = json.loads(cache.read_text())
        if data.get("stamp") == stamp:
            return data
    cap = cv2.VideoCapture(str(path))
    native = cap.get(cv2.CAP_PROP_FPS) or 30.0
    step = max(1, round(native / fps))
    ex = FeatureExtractor()
    rows: list[dict[str, float]] = []
    i = 0
    while True:
        ok, img = cap.read()
        if not ok:
            break
        if i % step == 0:
            rows.append(ex.extract(i / native, np.asarray(img, dtype=np.uint8)).as_dict())
        i += 1
    cap.release()
    roi = ex.roi
    data = {
        "stamp": stamp,
        "fps": fps,
        "duration_s": i / native,
        "rows": rows,
        "roi": None if roi is None else roi.__dict__,
    }
    cache.write_text(json.dumps(data))
    return data


def load_clip(path: Path) -> Clip:
    """Video + sidecar + features."""
    meta = json.loads(path.with_suffix(".json").read_text())
    f = extract_features(path)
    rows = f["rows"]
    return Clip(
        path,
        float(meta["done_s"]),
        float(f["duration_s"]),
        bool(meta.get("synthetic")),
        [r["t"] for r in rows],
        [r["flow"] for r in rows],
        [r["uniformity"] for r in rows],
        [r["brightness"] for r in rows],
    )


def detect_done(clip: Clip, params: MixingParams) -> float | None:
    """When the core reports ``MixingDone`` on this clip, if it does."""
    core = MixingCore(params)
    for t, fl, u, b in zip(clip.t, clip.flow, clip.uniformity, clip.brightness, strict=True):
        if any(isinstance(e, MixingDoneEvent) for e in core.update(t, fl, u, b)):
            return t
    return None


def cost(clip: Clip, done: float | None) -> float:
    """Absolute timing error, or the miss penalty."""
    if done is None:
        return 2 * max(0.0, clip.duration_s - clip.done_s) + 10.0
    return abs(done - clip.done_s)


def candidates(n_random: int, seed: int = 0) -> list[dict[str, float]]:
    """The grid plus ``n_random`` uniform samples from ``RANGES``."""
    keys = list(GRID)
    out = [dict(zip(keys, vals, strict=True)) for vals in itertools.product(*GRID.values())]
    rng = random.Random(seed)
    for _ in range(n_random):
        out.append({k: round(rng.uniform(*RANGES[k]), 4) for k in keys})
    return out


@dataclass
class TuneResult:
    """Everything the report needs."""

    clips: list[Clip]
    default: dict[str, float]
    best: dict[str, float]
    errors_default: list[float | None]
    errors_best: list[float | None]
    loo_errors: list[float]
    n_candidates: int

    @property
    def synthetic_only(self) -> bool:
        """No real footage was used."""
        return all(c.synthetic for c in self.clips)


def tune(
    clips: Sequence[Clip], n_random: int = 150, base: MixingParams | None = None
) -> TuneResult:
    """Search the parameters."""
    base = base or MixingParams.for_camera()
    cands = candidates(n_random)
    table: list[list[float]] = []
    dones: list[list[float | None]] = []
    for c in cands:
        p = base.with_overrides(c)
        ds = [detect_done(clip, p) for clip in clips]
        dones.append(ds)
        table.append([cost(clip, d) for clip, d in zip(clips, ds, strict=True)])
    totals = [statistics.fmean(row) for row in table]
    bi = min(range(len(cands)), key=totals.__getitem__)
    loo = []
    for k in range(len(clips)):
        if len(clips) < 2:
            break
        others = [statistics.fmean(row[:k] + row[k + 1 :]) for row in table]
        j = min(range(len(cands)), key=others.__getitem__)
        loo.append(table[j][k])

    def signed(ds: list[float | None]) -> list[float | None]:
        return [
            None if d is None else round(d - c.done_s, 2) for c, d in zip(clips, ds, strict=True)
        ]

    default_dones = [detect_done(clip, base) for clip in clips]
    return TuneResult(
        list(clips),
        base.tuned(),
        base.with_overrides(cands[bi]).tuned(),
        signed(default_dones),
        signed(dones[bi]),
        loo,
        len(cands),
    )


def _fmt_err(e: float | None) -> str:
    return "missed" if e is None else f"{e:+.1f} s"


def report(res: TuneResult, recipe_step: str | None = None) -> str:
    """Markdown report."""
    kind = "SYNTHETIC videos only" if res.synthetic_only else "real videos"
    lines = ["# Mixing detector tuning report", ""]
    if res.synthetic_only:
        lines += [
            "> **Real tuning has NOT been done.** No labeled videos were found in",
            "> `data/mixing_videos/`, so these numbers come from synthetic videos",
            "> (`app/vision/mixing_synth.py`): a colour field blending exponentially, a circling",
            "> spoon, noise, moving shadows and lighting drift. They show the tuner works; they",
            "> say little about real batters. Record 5+ real mixing videos, label them with",
            "> `python -m app.vision.tune_mixing serve`, and re-run `tune`.",
            "",
        ]
    lines += [
        f"Generated by `python -m app.vision.tune_mixing tune` on {len(res.clips)} {kind}, "
        f"{res.n_candidates} parameter sets (grid + random). Timing error = detected done − "
        "labeled done (negative = too early). A miss costs twice the time left plus 10 s in the "
        "search.",
        "",
        "| Video | Labeled done | Defaults | Tuned |",
        "|---|---|---|---|",
    ]
    for c, d, b in zip(res.clips, res.errors_default, res.errors_best, strict=True):
        tag = " (synthetic)" if c.synthetic else ""
        lines.append(f"| {c.path.stem}{tag} | {c.done_s:.1f} s | {_fmt_err(d)} | {_fmt_err(b)} |")

    def mae(errs: list[float | None]) -> str:
        hit = [abs(e) for e in errs if e is not None]
        miss = sum(e is None for e in errs)
        return (f"{statistics.fmean(hit):.1f} s" if hit else "n/a") + f", {miss} missed"

    lines += [
        "",
        f"- Mean absolute error, defaults: {mae(res.errors_default)}",
        f"- Mean absolute error, tuned (in-sample, optimistic): {mae(res.errors_best)}",
    ]
    if res.loo_errors:
        lines.append(
            f"- Leave-one-out error (tuned on the others, tested on each held-out video): "
            f"{statistics.fmean(res.loo_errors):.1f} s on average (miss penalty included). "
            "This is the honest estimate for a new video."
        )
    lines += ["", "## Parameters", "", "| Parameter | Default | Tuned |", "|---|---|---|"]
    for k in res.best:
        lines.append(f"| `{k}` | {res.default[k]:g} | {res.best[k]:g} |")
    lines += [""]
    if recipe_step:
        lines.append(f"Written to `{recipe_step}` (`completion.detector`).")
    else:
        lines.append("Not written to any recipe (use `--recipe R --step S --write`).")
    lines += ["", "See `docs/mixing_detector.md` for what the detector can and cannot do.", ""]
    return "\n".join(lines)


def write_recipe_params(recipe_path: Path, step_id: str, params: dict[str, float]) -> None:
    """Set ``completion.detector`` on a mixing step, editing the JSON text minimally."""
    text = recipe_path.read_text()
    m = re.search(r'"id":\s*"' + re.escape(step_id) + r'"', text)
    if m is None:
        raise ValueError(f"step {step_id!r} not found in {recipe_path}")
    c = text.find('"completion":', m.end())
    if c < 0:
        raise ValueError(f"step {step_id!r} has no completion")
    start = text.index("{", c)
    depth, end = 0, start
    for end in range(start, len(text)):
        depth += {"{": 1, "}": -1}.get(text[end], 0)
        if depth == 0:
            break
    comp = json.loads(text[start : end + 1])
    if comp.get("kind") != "mixing_done":
        raise ValueError(f"step {step_id!r} is not a mixing_done step")
    comp["detector"] = {k: round(v, 4) for k, v in params.items()}
    text = text[:start] + json.dumps(comp) + text[end + 1 :]
    json.loads(text)  # still valid
    recipe_path.write_text(text)


def ensure_videos(folder: Path) -> list[Path]:
    """Labeled videos, generating synthetic ones if there are none."""
    vids = labeled_videos(folder)
    if not vids:
        synth = folder / "synthetic"
        for spec in default_specs():
            if not (synth / f"{spec.name}.avi").exists():
                write_video(spec, synth)
        vids = labeled_videos(folder)
    return vids


# --- labeling page -------------------------------------------------------------------------
PAGE = """<!doctype html><html><head><meta charset="utf-8"><title>Mixing tuner</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
body{font-family:system-ui,sans-serif;margin:16px;background:#fafaf7;color:#222}
video{width:100%;max-width:640px;background:#000}canvas{width:100%;max-width:960px;height:220px;border:1px solid #ccc;background:#fff}
button,select{font-size:15px;padding:6px 10px;margin:4px}#status{color:#555}
</style></head><body>
<h1>Mixing tuner</h1>
<p>Pick a video, play it, pause where the batter is truly mixed, and press <b>Mark done here</b>.
Then run <code>python -m app.vision.tune_mixing tune</code>.</p>
<select id="pick"></select> <span id="status"></span><br>
<video id="v" controls muted></video><br>
<button id="mark">Mark done here</button>
<canvas id="c" width="960" height="220"></canvas>
<p><span style="color:#1f77b4">■ uniformity</span> (falls as it mixes) ·
<span style="color:#ff7f0e">■ flow</span> (mixing motion) · <span style="color:#2ca02c">| labeled done</span>
· <span style="color:#d62728">| detector (current defaults)</span></p>
<script>
const pick=document.getElementById('pick'),v=document.getElementById('v'),c=document.getElementById('c'),
st=document.getElementById('status');let cur=null,feat=null,meta=null;
async function load(){const list=await (await fetch('api/videos')).json();
 pick.innerHTML=list.map(x=>`<option>${x.name}</option>`).join('');if(list.length)open(list[0].name);}
async function open(name){cur=name;v.src='video/'+encodeURIComponent(name);
 const d=await (await fetch('api/features/'+encodeURIComponent(name))).json();feat=d.rows;meta=d.meta;draw();
 st.textContent=meta.done_s!=null?`labeled done at ${meta.done_s.toFixed(1)} s`:'not labeled';}
function draw(){const g=c.getContext('2d');g.clearRect(0,0,c.width,c.height);if(!feat||!feat.length)return;
 const T=feat[feat.length-1].t||1,x=t=>t/T*c.width;
 const line=(k,col)=>{const vs=feat.map(r=>r[k]),lo=Math.min(...vs),hi=Math.max(...vs)||1;
  g.strokeStyle=col;g.beginPath();feat.forEach((r,i)=>{const y=c.height-10-(r[k]-lo)/(hi-lo||1)*(c.height-20);
  i?g.lineTo(x(r.t),y):g.moveTo(x(r.t),y)});g.stroke();};
 line('uniformity','#1f77b4');line('flow','#ff7f0e');
 const vline=(t,col)=>{if(t==null)return;g.strokeStyle=col;g.beginPath();g.moveTo(x(t),0);g.lineTo(x(t),c.height);g.stroke();};
 vline(meta.done_s,'#2ca02c');vline(meta.detected_s,'#d62728');vline(v.currentTime,'#888');}
v.ontimeupdate=draw;pick.onchange=()=>open(pick.value);
document.getElementById('mark').onclick=async()=>{const r=await fetch('api/label/'+encodeURIComponent(cur),
 {method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({done_s:v.currentTime})});
 if(r.ok){meta.done_s=v.currentTime;st.textContent=`labeled done at ${v.currentTime.toFixed(1)} s (saved)`;draw();}};
c.onclick=e=>{const r=c.getBoundingClientRect();if(feat)v.currentTime=(e.clientX-r.left)/r.width*feat[feat.length-1].t;};
load();
</script></body></html>"""


def make_handler(folder: Path) -> type[BaseHTTPRequestHandler]:
    """HTTP handler bound to a videos folder (local use only)."""

    def find(name: str) -> Path | None:
        for p in sorted(folder.glob("**/*")):
            if p.suffix.lower() in VIDEO_EXT and p.name == name:
                return p
        return None

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:
            return None

        def _json(self, obj: Any, code: int = 200) -> None:
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            from urllib.parse import unquote

            path = unquote(self.path)
            if path in ("/", "/index.html"):
                body = PAGE.encode()
                self.send_response(200)
                self.send_header("content-type", "text/html; charset=utf-8")
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif path == "/api/videos":
                vids = [p for p in sorted(folder.glob("**/*")) if p.suffix.lower() in VIDEO_EXT]
                self._json([{"name": p.name} for p in vids])
            elif path.startswith("/api/features/") and (p := find(path.rsplit("/", 1)[1])):
                f = extract_features(p)
                side = p.with_suffix(".json")
                meta = json.loads(side.read_text()) if side.exists() else {}
                clip = Clip(
                    p,
                    float(meta.get("done_s", 0)),
                    f["duration_s"],
                    False,
                    [r["t"] for r in f["rows"]],
                    [r["flow"] for r in f["rows"]],
                    [r["uniformity"] for r in f["rows"]],
                    [r["brightness"] for r in f["rows"]],
                )
                self._json(
                    {
                        "rows": f["rows"],
                        "meta": {
                            "done_s": meta.get("done_s"),
                            "detected_s": detect_done(clip, MixingParams.for_camera()),
                        },
                    }
                )
            elif path.startswith("/video/") and (p := find(path.rsplit("/", 1)[1])):
                data = p.read_bytes()
                self.send_response(200)
                ctype = {".mp4": "video/mp4", ".webm": "video/webm"}.get(
                    p.suffix.lower(), "video/x-msvideo"
                )
                self.send_header("content-type", ctype)
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            else:
                self._json({"error": "not found"}, 404)

        def do_POST(self) -> None:
            from urllib.parse import unquote

            path = unquote(self.path)
            if path.startswith("/api/label/") and (p := find(path.rsplit("/", 1)[1])):
                n = int(self.headers.get("content-length", "0"))
                done = float(json.loads(self.rfile.read(n))["done_s"])
                side = p.with_suffix(".json")
                meta = json.loads(side.read_text()) if side.exists() else {}
                meta["done_s"] = round(done, 2)
                side.write_text(json.dumps(meta, indent=2) + "\n")
                self._json({"ok": True})
            else:
                self._json({"error": "not found"}, 404)

    return Handler


def serve(folder: Path, port: int = 8765, block: bool = True) -> ThreadingHTTPServer:
    """Serve the labeling page on 127.0.0.1 only."""
    folder.mkdir(parents=True, exist_ok=True)
    httpd = ThreadingHTTPServer(("127.0.0.1", port), make_handler(folder))
    if block:
        print(f"open http://127.0.0.1:{httpd.server_address[1]}/  (videos: {folder})")
        httpd.serve_forever()
    else:
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd


def main(argv: list[str] | None = None) -> None:
    """Entry point."""
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("tune")
    t.add_argument("--videos", type=Path, default=VIDEOS)
    t.add_argument("--random", type=int, default=150)
    t.add_argument("--recipe")
    t.add_argument("--step")
    t.add_argument("--write", action="store_true")
    t.add_argument("--report", type=Path, default=REPORT)
    s = sub.add_parser("synth")
    s.add_argument("--out", type=Path, default=VIDEOS / "synthetic")
    v = sub.add_parser("serve")
    v.add_argument("--videos", type=Path, default=VIDEOS)
    v.add_argument("--port", type=int, default=8765)
    args = ap.parse_args(argv)
    if args.cmd == "synth":
        for spec in default_specs():
            print(write_video(spec, args.out))
        return
    if args.cmd == "serve":
        serve(args.videos, args.port)
        return
    clips = [load_clip(p) for p in ensure_videos(args.videos)]
    res = tune(clips, args.random)
    target = None
    if args.write:
        if not (args.recipe and args.step):
            raise SystemExit("--write needs --recipe and --step")
        from app.recipes.loader import find_recipe

        path = find_recipe(args.recipe)
        write_recipe_params(path, args.step, res.best)
        target = f"{path.name}: {args.step}"
    text = report(res, target)
    args.report.write_text(text)
    print(text)


if __name__ == "__main__":
    main()
