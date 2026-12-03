// Browser camera protocol (docs/camera_protocol.md). Mirrors backend/app/vision/camera_protocol.py;
// both are checked against data/fixtures/camera_frame_vector.json.

export const CAMERA_PROTOCOL_VERSION = 1;
export const KIND_JPEG = 1;
export const HEADER_BYTES = 16;
export const MAX_FRAME_BYTES = 512 * 1024;

/** Header (little endian): u8 version, u8 kind, u16 reserved, u32 seq, f64 capture time (ms). */
export function encodeCameraFrame(seq: number, captureMs: number, jpeg: Uint8Array): Uint8Array {
  const out = new Uint8Array(HEADER_BYTES + jpeg.length);
  const v = new DataView(out.buffer);
  v.setUint8(0, CAMERA_PROTOCOL_VERSION);
  v.setUint8(1, KIND_JPEG);
  v.setUint16(2, 0, true);
  v.setUint32(4, seq >>> 0, true);
  v.setFloat64(8, captureMs, true);
  out.set(jpeg, HEADER_BYTES);
  return out;
}

export interface DecodedCameraFrame {
  seq: number;
  captureMs: number;
  jpeg: Uint8Array;
}

export function decodeCameraFrame(buf: Uint8Array): DecodedCameraFrame {
  if (buf.length < HEADER_BYTES) throw new Error("frame shorter than the 16-byte header");
  const v = new DataView(buf.buffer, buf.byteOffset, buf.byteLength);
  if (v.getUint8(0) !== CAMERA_PROTOCOL_VERSION) throw new Error("unsupported version");
  if (v.getUint8(1) !== KIND_JPEG) throw new Error("unknown frame kind");
  return { seq: v.getUint32(4, true), captureMs: v.getFloat64(8, true), jpeg: buf.subarray(HEADER_BYTES) };
}

export interface CameraHello {
  type: "hello";
  protocol: number;
  width: number;
  height: number;
  fps: number;
}

/** One tag found by the camera test page (``/ws/camera?purpose=test``). */
export interface TestMarker {
  id: number;
  corners: [number, number][];
  ingredient: string | null;
  label: string | null;
}

export interface FrameQualityInfo {
  brightness: number;
  glare_fraction: number;
  glare: boolean;
  dark: boolean;
}

export interface CameraDetections {
  type: "detections";
  seq: number;
  frame_size?: [number, number];
  markers?: TestMarker[];
  quality?: FrameQualityInfo | null;
  fps?: number;
  ms?: number;
  dropped?: number;
  error?: string;
}

export type CameraServerMessage =
  | CameraDetections
  | { type: "welcome"; protocol: number; fps: number; max_bytes: number }
  | { type: "rate"; fps: number }
  | { type: "error"; code: string; message: string; fatal: boolean };

export function cameraHello(width: number, height: number, fps: number): CameraHello {
  return { type: "hello", protocol: CAMERA_PROTOCOL_VERSION, width, height, fps };
}
