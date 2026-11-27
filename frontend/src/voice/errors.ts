/** Client-side voice error states and their user-facing messages. */

export type VoiceErrorCode =
  | "permission_denied"
  | "no_device"
  | "device_busy"
  | "device_lost"
  | "insecure_context"
  | "unsupported"
  | "disconnected"
  | "unknown";

export const ERROR_MESSAGES: Record<VoiceErrorCode, string> = {
  permission_denied: "Microphone permission was denied. Allow microphone access for this site in the browser's address bar, then press Start again.",
  no_device: "No microphone was found. Plug one in or check your system sound settings.",
  device_busy: "The microphone is in use by another application or can't be opened.",
  device_lost: "The microphone was disconnected. Reconnect it and press Start again.",
  insecure_context: "The microphone only works over HTTPS or on localhost. See docs/dev_https.md.",
  unsupported: "This browser doesn't support AudioWorklet. Use a recent Chrome, Edge, Firefox or Safari.",
  disconnected: "Lost connection to the assistant. Reconnecting…",
  unknown: "Something went wrong with the microphone.",
};

export class VoiceError extends Error {
  constructor(
    readonly code: VoiceErrorCode,
    override readonly cause?: unknown,
  ) {
    super(ERROR_MESSAGES[code]);
  }
}

/** Map a getUserMedia / AudioContext error to a code. */
export function classifyMediaError(err: unknown): VoiceErrorCode {
  const name = typeof err === "object" && err !== null && "name" in err ? String((err as { name: unknown }).name) : "";
  switch (name) {
    case "NotAllowedError":
    case "PermissionDeniedError":
    case "SecurityError":
      return "permission_denied";
    case "NotFoundError":
    case "DevicesNotFoundError":
    case "OverconstrainedError":
      return "no_device";
    case "NotReadableError":
    case "TrackStartError":
    case "AbortError":
      return "device_busy";
    default:
      return "unknown";
  }
}
