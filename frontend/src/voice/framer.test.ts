import { describe, expect, it } from "vitest";
import { Framer, dbfs, floatToInt16 } from "./framer";

describe("Framer", () => {
  it("emits exact 320-sample frames and keeps the remainder", () => {
    const f = new Framer(320);
    expect(f.push(new Float32Array(300))).toHaveLength(0);
    const out = f.push(new Float32Array(500));
    expect(out).toHaveLength(2);
    expect(out.every((fr) => fr.length === 320)).toBe(true);
    expect(f.pending).toBe(160);
  });

  it("converts and clips like the backend", () => {
    expect(floatToInt16(0)).toBe(0);
    expect(floatToInt16(1)).toBe(32767);
    expect(floatToInt16(-1)).toBe(-32768);
    expect(floatToInt16(2)).toBe(32767);
    expect(floatToInt16(0.5)).toBe(16384);
  });

  it("measures dBFS", () => {
    expect(dbfs(new Float32Array(10))).toBe(-120);
    expect(dbfs(Float32Array.from([1, -1, 1, -1]))).toBeCloseTo(0, 5);
    expect(dbfs(Int16Array.from([16384, -16384]))).toBeCloseTo(-6.02, 1);
  });
});
