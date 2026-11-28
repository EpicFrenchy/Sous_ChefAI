import { describe, expect, it } from "vitest";
import { decodeCameraFrame, encodeCameraFrame } from "./protocol";

// Same values as data/fixtures/camera_frame_vector.json (read by the backend test).
const vector = {
  seq: 305419896,
  capture_ms: 1234.5,
  jpeg_hex: "ffd8ffe0010203ffd9",
  frame_hex: "010100007856341200000000004a9340ffd8ffe0010203ffd9",
};

const hex = (b: Uint8Array) => Array.from(b, (x) => x.toString(16).padStart(2, "0")).join("");
const unhex = (s: string) => new Uint8Array(s.match(/../g)!.map((x) => parseInt(x, 16)));

describe("camera protocol", () => {
  it("encodes the shared test vector byte for byte", () => {
    expect(hex(encodeCameraFrame(vector.seq, vector.capture_ms, unhex(vector.jpeg_hex)))).toBe(vector.frame_hex);
  });
  it("decodes it back", () => {
    const f = decodeCameraFrame(unhex(vector.frame_hex));
    expect(f.seq).toBe(vector.seq);
    expect(f.captureMs).toBe(vector.capture_ms);
    expect(hex(f.jpeg)).toBe(vector.jpeg_hex);
  });
  it("rejects short frames", () => {
    expect(() => decodeCameraFrame(new Uint8Array(4))).toThrow();
  });
});
