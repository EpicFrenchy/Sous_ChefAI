import { describe, expect, it } from "vitest";
import { dbfs } from "./framer";
import { StreamingResampler } from "./resampler";

function tone(freq: number, rate: number, seconds: number): Float32Array {
  return Float32Array.from({ length: Math.round(rate * seconds) }, (_, i) => 0.5 * Math.sin((2 * Math.PI * freq * i) / rate));
}

function zeroCrossingFreq(x: Float32Array, rate: number): number {
  let n = 0;
  for (let i = 1; i < x.length; i++) if ((x[i - 1] as number) < 0 !== (x[i] as number) < 0) n++;
  return (n / 2) * (rate / x.length);
}

describe("StreamingResampler", () => {
  for (const inRate of [48000, 44100, 16000, 8000]) {
    it(`keeps a 1 kHz tone at ${inRate} Hz -> 16 kHz`, () => {
      const r = new StreamingResampler(inRate, 16000);
      const out = r.process(tone(1000, inRate, 1));
      expect(Math.abs(out.length - 16000)).toBeLessThanOrEqual(2);
      const steady = out.slice(200);
      expect(zeroCrossingFreq(steady, 16000)).toBeCloseTo(1000, -1);
      expect(dbfs(steady)).toBeCloseTo(20 * Math.log10(0.5 / Math.SQRT2), 0);
    });
  }

  it("attenuates content above the output Nyquist (anti-aliasing)", () => {
    const r = new StreamingResampler(48000, 16000);
    const out = r.process(tone(12000, 48000, 0.5)).slice(200);
    expect(dbfs(out)).toBeLessThan(-30);
  });

  it("is chunking-invariant", () => {
    const x = tone(440, 48000, 0.3);
    const whole = new StreamingResampler(48000).process(x);
    const r = new StreamingResampler(48000);
    const parts: number[] = [];
    let i = 0;
    const sizes = [1, 128, 7, 480, 333, 1000];
    for (let k = 0; i < x.length; k++) {
      const n = sizes[k % sizes.length] as number;
      parts.push(...r.process(x.slice(i, i + n)));
      i += n;
    }
    expect(parts.length).toBe(whole.length);
    parts.forEach((v, j) => expect(v).toBeCloseTo(whole[j] as number, 5));
  });

  it("handles empty input", () => {
    expect(new StreamingResampler(48000).process(new Float32Array(0)).length).toBe(0);
  });
});
