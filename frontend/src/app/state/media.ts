import { create } from "zustand";

// Camera and microphone streams opened during setup and kept for the live screen and the recorder.

export type DeviceStatus = "idle" | "asking" | "ok" | "denied" | "missing" | "error";

interface MediaState {
  camera: MediaStream | null;
  mic: MediaStream | null;
  cameraStatus: DeviceStatus;
  micStatus: DeviceStatus;
  openCamera: () => Promise<void>;
  openMic: () => Promise<void>;
  release: () => void;
}

function statusFor(e: unknown): DeviceStatus {
  const name = (e as { name?: string })?.name;
  if (name === "NotAllowedError" || name === "SecurityError") return "denied";
  if (name === "NotFoundError" || name === "OverconstrainedError") return "missing";
  return "error";
}

export const useMedia = create<MediaState>((set, get) => ({
  camera: null,
  mic: null,
  cameraStatus: "idle",
  micStatus: "idle",
  async openCamera() {
    if (get().camera?.active) return;
    if (!navigator.mediaDevices?.getUserMedia) return set({ cameraStatus: "missing" });
    set({ cameraStatus: "asking" });
    try {
      const camera = await navigator.mediaDevices.getUserMedia({
        video: { width: { ideal: 1280 }, height: { ideal: 720 }, facingMode: "environment" }, audio: false,
      });
      set({ camera, cameraStatus: "ok" });
    } catch (e) {
      set({ cameraStatus: statusFor(e) });
    }
  },
  async openMic() {
    if (get().mic?.active) return;
    if (!navigator.mediaDevices?.getUserMedia) return set({ micStatus: "missing" });
    set({ micStatus: "asking" });
    try {
      const mic = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true }, video: false,
      });
      set({ mic, micStatus: "ok" });
    } catch (e) {
      set({ micStatus: statusFor(e) });
    }
  },
  release() {
    get().camera?.getTracks().forEach((t) => t.stop());
    get().mic?.getTracks().forEach((t) => t.stop());
    set({ camera: null, mic: null, cameraStatus: "idle", micStatus: "idle" });
  },
}));

export const DEVICE_HELP: Record<"camera" | "mic", Partial<Record<DeviceStatus, string>>> = {
  camera: {
    denied: "Camera access is blocked. Allow the camera in the browser's site settings (the icon left of the address), then check again.",
    missing: "No camera found. Connect one, or continue without: you'll tell the assistant which container you're using and say done when mixing is finished.",
    error: "The camera didn't start. Close other apps using it and check again.",
  },
  mic: {
    denied: "Microphone access is blocked. Allow the microphone in the browser's site settings, then check again.",
    missing: "No microphone found. You can still cook with the on-screen buttons.",
    error: "The microphone didn't start. Close other apps using it and check again.",
  },
};
