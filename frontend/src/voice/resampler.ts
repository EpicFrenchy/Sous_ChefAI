/**
 * Streaming resampler: device rate (usually 48 kHz) -> 16 kHz.
 *
 * Anti-alias windowed-sinc FIR low-pass at 0.45 * output rate, then fractional resampling by
 * linear interpolation. State (FIR history, fractional position) carries across chunks, so
 * splitting the input differently gives the same output.
 */
export class StreamingResampler {
  readonly inRate: number;
  readonly outRate: number;
  private readonly taps: Float32Array;
  private history: Float32Array;
  private readonly step: number;
  /** Position of the next output sample, in filtered-input samples relative to `prevLast`. */
  private pos = 0;
  private prev: number | null = null; // last filtered sample of the previous chunk

  constructor(inRate: number, outRate = 16000, numTaps = 63) {
    if (inRate <= 0 || outRate <= 0) throw new Error("rates must be positive");
    this.inRate = inRate;
    this.outRate = outRate;
    this.step = inRate / outRate;
    this.taps = inRate > outRate ? lowpass(numTaps, (0.45 * outRate) / inRate) : identity();
    this.history = new Float32Array(this.taps.length - 1);
  }

  /** Resample one chunk. */
  process(input: Float32Array): Float32Array {
    const filtered = this.filter(input);
    // Sequence for this chunk: [prev, ...filtered] (index 0 is the previous chunk's last sample).
    const offset = this.prev === null ? 0 : 1;
    const len = filtered.length + offset;
    if (len === 0) return new Float32Array(0);
    const at = (i: number): number => (i < offset ? (this.prev as number) : (filtered[i - offset] as number));
    const out: number[] = [];
    let p = this.pos;
    while (p <= len - 1) {
      const i = Math.floor(p);
      const frac = p - i;
      const a = at(i);
      out.push(i + 1 < len ? a + (at(i + 1) - a) * frac : a);
      p += this.step;
    }
    // Re-base so this chunk's last sample is index 0 of the next chunk.
    this.pos = p - (len - 1);
    this.prev = at(len - 1);
    return Float32Array.from(out);
  }

  private filter(input: Float32Array): Float32Array {
    const n = this.taps.length;
    if (n === 1) return input.slice();
    const buf = new Float32Array(this.history.length + input.length);
    buf.set(this.history);
    buf.set(input, this.history.length);
    const out = new Float32Array(input.length);
    for (let i = 0; i < input.length; i++) {
      let acc = 0;
      for (let k = 0; k < n; k++) acc += (this.taps[k] as number) * (buf[i + n - 1 - k] as number);
      out[i] = acc;
    }
    this.history = buf.slice(buf.length - (n - 1));
    return out;
  }
}

function identity(): Float32Array {
  return Float32Array.from([1]);
}

/** Hamming-windowed sinc low-pass, `cutoff` as a fraction of the sample rate. */
export function lowpass(numTaps: number, cutoff: number): Float32Array {
  const h = new Float32Array(numTaps);
  const m = (numTaps - 1) / 2;
  let sum = 0;
  for (let i = 0; i < numTaps; i++) {
    const t = i - m;
    const sinc = t === 0 ? 2 * cutoff : Math.sin(2 * Math.PI * cutoff * t) / (Math.PI * t);
    const w = 0.54 - 0.46 * Math.cos((2 * Math.PI * i) / (numTaps - 1));
    h[i] = sinc * w;
    sum += h[i] as number;
  }
  for (let i = 0; i < numTaps; i++) h[i] = (h[i] as number) / sum;
  return h;
}
