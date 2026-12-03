import { useEffect, useState } from "react";
import { CameraStream } from "../../camera/capture";
import { wsUrl } from "./cookSocket";

export type UplinkState = "off" | "connecting" | "streaming" | "error";

/** Streams this browser's camera to the session's tag detector (``/ws/camera?session=``),
 * reconnecting with backoff. Off when ``stream`` is null or ``enabled`` is false. */
export function useCameraUplink(sessionId: string, stream: MediaStream | null, enabled: boolean): UplinkState {
  const [state, setState] = useState<UplinkState>("off");
  useEffect(() => {
    if (!enabled || !stream) {
      setState("off");
      return;
    }
    let cam: CameraStream | null = null;
    let stopped = false;
    let attempt = 0;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const connect = () => {
      if (stopped) return;
      setState(attempt ? "connecting" : "connecting");
      cam = new CameraStream({
        url: wsUrl(`/ws/camera?session=${encodeURIComponent(sessionId)}`),
        stream,
        width: 960,
        onMessage: (m) => {
          if (m.type === "welcome") {
            attempt = 0;
            setState("streaming");
          } else if (m.type === "error" && m.fatal) {
            setState("error");
          }
        },
        onClose: () => {
          if (stopped) return;
          attempt += 1;
          setState("connecting");
          timer = setTimeout(connect, Math.min(8000, 500 * 2 ** attempt));
        },
      });
      cam.start().catch(() => setState("error"));
    };
    connect();
    return () => {
      stopped = true;
      clearTimeout(timer);
      cam?.stop();
    };
  }, [sessionId, stream, enabled]);
  return state;
}
