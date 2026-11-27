import { describe, expect, it } from "vitest";
import { FLAG_MUTED, FrameKind, ProtocolError, decodeFrame, encodeFrame, helloMessage, parseServerMessage } from "./protocol";

// Same vector as backend/tests/unit/test_voice_protocol.py::test_shared_vector.
const VECTOR = "0102000004030201d0c0b0a00100ffffff7f0080";

const hex = (b: ArrayBuffer) => [...new Uint8Array(b)].map((x) => x.toString(16).padStart(2, "0")).join("");

describe("binary frames", () => {
  it("matches the shared vector", () => {
    const buf = encodeFrame(FrameKind.MicPcm, 0x01020304, 0xa0b0c0d0, Int16Array.from([1, -1, 32767, -32768]), FLAG_MUTED);
    expect(hex(buf)).toBe(VECTOR);
  });

  it("round-trips", () => {
    const s = Int16Array.from({ length: 320 }, (_, i) => (i * 97) % 65536 - 32768);
    const f = decodeFrame(encodeFrame(FrameKind.TtsPcm, 2 ** 32 + 5, 42, s));
    expect(f.kind).toBe(FrameKind.TtsPcm);
    expect(f.seq).toBe(5); // wraps
    expect(f.ref).toBe(42);
    expect([...f.samples]).toEqual([...s]);
  });

  it("rejects bad frames", () => {
    expect(() => decodeFrame(new ArrayBuffer(4))).toThrow(ProtocolError);
    const bad = new Uint8Array(12);
    bad[0] = 9;
    expect(() => decodeFrame(bad.buffer)).toThrow(/unknown frame kind/);
    const odd = new Uint8Array(13);
    odd[0] = 1;
    expect(() => decodeFrame(odd.buffer)).toThrow(/whole 16-bit/);
  });
});

describe("json", () => {
  it("hello has the required fields", () => {
    expect(helloMessage("abc")).toMatchObject({ type: "hello", protocol: 1, session_id: "abc", sample_rate: 16000, frame_samples: 320 });
  });
  it("parses server messages", () => {
    expect(parseServerMessage('{"type":"pong","t":3}')).toEqual({ type: "pong", t: 3 });
    expect(() => parseServerMessage("nope")).toThrow(ProtocolError);
    expect(() => parseServerMessage('{"x":1}')).toThrow(/without type/);
  });
});
