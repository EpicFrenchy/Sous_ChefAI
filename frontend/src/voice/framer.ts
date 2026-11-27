/** Accumulates resampled float audio and emits fixed-size Int16 frames (320 samples = 20 ms). */
export class Framer {
  private buf: Int16Array;
  private fill = 0;

  constructor(readonly frameSamples = 320) {
    this.buf = new Int16Array(frameSamples);
  }

  /** Push samples; returns complete frames (each a new Int16Array). */
  push(samples: Float32Array): Int16Array[] {
    const out: Int16Array[] = [];
    for (let i = 0; i < samples.length; i++) {
      this.buf[this.fill++] = floatToInt16(samples[i] as number);
      if (this.fill === this.frameSamples) {
        out.push(this.buf);
        this.buf = new Int16Array(this.frameSamples);
        this.fill = 0;
      }
    }
    return out;
  }

  /** Samples waiting for a complete frame. */
  get pending(): number {
    return this.fill;
  }
}

/** Float in [-1, 1] -> int16 with clipping (same rounding as the backend). */
export function floatToInt16(x: number): number {
  const c = Math.max(-1, Math.min(32767 / 32768, x));
  return Math.round(c * 32768);
}

/** RMS level in dBFS (-120 for silence). */
export function dbfs(samples: Float32Array | Int16Array): number {
  if (samples.length === 0) return -120;
  const scale = samples instanceof Int16Array ? 1 / 32768 : 1;
  let acc = 0;
  for (let i = 0; i < samples.length; i++) {
    const v = (samples[i] as number) * scale;
    acc += v * v;
  }
  const rms = Math.sqrt(acc / samples.length);
  return rms > 1e-6 ? 20 * Math.log10(rms) : -120;
}
