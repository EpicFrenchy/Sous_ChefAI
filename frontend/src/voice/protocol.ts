/**
 * Voice WebSocket protocol v1 (client side). Spec: docs/voice_protocol.md.
 * Mirrors backend/app/voice/protocol.py; both are tested against the same byte vector.
 */

export const PROTOCOL_VERSION = 1;
export const MIC_SAMPLE_RATE = 16000;
export const FRAME_SAMPLES = 320; // 20 ms
export const HEADER_BYTES = 12;
export const KEEPALIVE_MS = 10_000;
export const DEAD_AFTER_MS = 30_000;

export enum FrameKind {
  MicPcm = 1,
  TtsPcm = 2,
}

export const FLAG_LAST = 1;
export const FLAG_MUTED = 2;

export interface Frame {
  kind: FrameKind;
  flags: number;
  seq: number;
  ref: number;
  /** Little-endian s16 samples. */
  samples: Int16Array;
}

export class ProtocolError extends Error {}

/** Encode a binary frame. Payload samples are written little-endian regardless of host. */
export function encodeFrame(kind: FrameKind, seq: number, ref: number, samples: Int16Array, flags = 0): ArrayBuffer {
  const buf = new ArrayBuffer(HEADER_BYTES + samples.length * 2);
  const v = new DataView(buf);
  v.setUint8(0, kind);
  v.setUint8(1, flags);
  v.setUint16(2, 0, true);
  v.setUint32(4, seq >>> 0, true);
  v.setUint32(8, ref >>> 0, true);
  for (let i = 0; i < samples.length; i++) v.setInt16(HEADER_BYTES + i * 2, samples[i] ?? 0, true);
  return buf;
}

/** Decode a binary frame. */
export function decodeFrame(buf: ArrayBuffer): Frame {
  if (buf.byteLength < HEADER_BYTES) throw new ProtocolError(`frame too short (${buf.byteLength} bytes)`);
  const v = new DataView(buf);
  const kind = v.getUint8(0);
  if (kind !== FrameKind.MicPcm && kind !== FrameKind.TtsPcm) throw new ProtocolError(`unknown frame kind ${kind}`);
  const n = (buf.byteLength - HEADER_BYTES) / 2;
  if (!Number.isInteger(n)) throw new ProtocolError("PCM payload must be whole 16-bit samples");
  const samples = new Int16Array(n);
  for (let i = 0; i < n; i++) samples[i] = v.getInt16(HEADER_BYTES + i * 2, true);
  return { kind, flags: v.getUint8(1), seq: v.getUint32(4, true), ref: v.getUint32(8, true), samples };
}

// --- JSON messages ---------------------------------------------------------------------

export type TurnState = "listening" | "user_speaking" | "processing" | "assistant_speaking";

export type ClientMessage =
  | { type: "hello"; protocol: number; session_id: string | null; sample_rate: number; frame_samples: number; client: string }
  | { type: "ping" | "pong"; t: number }
  | { type: "playback"; event: "started" | "ended" | "interrupted"; utt_id: number; t: number }
  | { type: "ptt"; pressed: boolean }
  | { type: "settings"; duplex?: "full" | "half"; ptt?: boolean; verbosity?: string; voice?: string; rate?: number; volume?: number }
  | { type: "text"; text: string }
  | { type: "selftest"; action: "start" };

export type ServerMessage =
  | { type: "welcome"; protocol: number; session_id: string; resumed: boolean; sample_rate: number; frame_samples: number; keepalive_s: number; resume_ttl_s: number }
  | { type: "ping" | "pong"; t: number }
  | { type: "level"; dbfs: number; peak_dbfs: number }
  | { type: "vad"; speaking: boolean; prob: number }
  | { type: "state"; turn: TurnState; duplex: "full" | "half"; ptt: boolean }
  | { type: "transcript"; utt: number; text: string; final: boolean; confidence: number; stt_ms: number }
  | { type: "intent"; utt: number; intent: string; slot: string | null; confidence: number; layer: string; accepted: boolean; reason: string }
  | { type: "speak"; utt_id: number; text: string; priority: string; key?: string; sample_rate: number; sentence: number; sentences: number }
  | { type: "volume"; gain: number }
  | { type: "speak_end"; utt_id: number }
  | { type: "stop_audio"; utt_ids: number[] | null; reason: string }
  | { type: "step"; order: number; total: number; text: string }
  | { type: "metrics"; name: string; ms: number; [k: string]: unknown }
  | { type: "selftest"; [k: string]: unknown }
  | { type: "error"; code: string; message: string; fatal: boolean };

export function helloMessage(sessionId: string | null): ClientMessage {
  return {
    type: "hello",
    protocol: PROTOCOL_VERSION,
    session_id: sessionId,
    sample_rate: MIC_SAMPLE_RATE,
    frame_samples: FRAME_SAMPLES,
    client: typeof navigator !== "undefined" ? navigator.userAgent : "node",
  };
}

export function parseServerMessage(text: string): ServerMessage {
  let obj: unknown;
  try {
    obj = JSON.parse(text);
  } catch {
    throw new ProtocolError("invalid JSON");
  }
  if (typeof obj !== "object" || obj === null || typeof (obj as { type?: unknown }).type !== "string") {
    throw new ProtocolError("message without type");
  }
  return obj as ServerMessage;
}
