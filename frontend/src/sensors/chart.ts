// Tiny canvas line charts for the sensor dashboard (no dependencies).

export class Series {
  readonly t: number[] = [];
  readonly v: (number | null)[] = [];
  constructor(private readonly windowS: number) {}

  push(t: number, v: number | null): void {
    this.t.push(t);
    this.v.push(v);
    const cut = t - this.windowS;
    while (this.t.length && (this.t[0] as number) < cut) {
      this.t.shift();
      this.v.shift();
    }
  }

  range(): [number, number] | null {
    const vs = this.v.filter((x): x is number => x != null);
    if (!vs.length) return null;
    return [Math.min(...vs), Math.max(...vs)];
  }
}

export function fmt(x: number | null | undefined, digits = 1): string {
  return x == null || Number.isNaN(x) ? "–" : x.toFixed(digits);
}

/** Draw series on a shared time axis. ``normalize`` scales each series to its own range. */
export function drawSeries(
  c: HTMLCanvasElement, series: Series[], colors: string[], hline: number | null, normalize = false,
): void {
  const g = c.getContext("2d");
  if (!g) return;
  const W = c.width, H = c.height, pad = 6;
  g.clearRect(0, 0, W, H);
  const ts = series.flatMap((s) => s.t);
  if (!ts.length) return;
  const t0 = Math.min(...ts), t1 = Math.max(...ts, t0 + 1);
  const shared = series.map((s) => s.range()).filter((r): r is [number, number] => r != null);
  let lo = Math.min(...shared.map((r) => r[0])), hi = Math.max(...shared.map((r) => r[1]));
  if (hline != null) { lo = Math.min(lo, hline); hi = Math.max(hi, hline); }
  if (hi - lo < 1e-9) hi = lo + 1;
  const x = (t: number) => pad + ((t - t0) / (t1 - t0)) * (W - 2 * pad);
  series.forEach((s, i) => {
    const r: [number, number] | null = normalize ? s.range() : [lo, hi];
    if (!r) return;
    const a = r[0];
    const b = r[1] - r[0] < 1e-9 ? r[0] + 1 : r[1];
    const y = (v: number) => H - pad - ((v - a) / (b - a)) * (H - 2 * pad);
    g.strokeStyle = colors[i] ?? "#888";
    g.lineWidth = 2;
    g.beginPath();
    let started = false;
    s.t.forEach((t, k) => {
      const v = s.v[k];
      if (v == null) { started = false; return; }
      if (started) g.lineTo(x(t), y(v)); else { g.moveTo(x(t), y(v)); started = true; }
    });
    g.stroke();
  });
  if (hline != null && !normalize) {
    const y = H - pad - ((hline - lo) / (hi - lo)) * (H - 2 * pad);
    g.strokeStyle = "#2b8a3e";
    g.setLineDash([6, 4]);
    g.beginPath(); g.moveTo(pad, y); g.lineTo(W - pad, y); g.stroke();
    g.setLineDash([]);
  }
}
