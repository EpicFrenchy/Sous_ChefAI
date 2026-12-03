import { useEffect, useRef, useState } from "react";
import { CameraStream } from "../../camera/capture";
import type { CameraServerMessage } from "../../camera/protocol";
import { wsUrl } from "./cookSocket";

export type UplinkState = "off" | "connecting" | "streaming" | "error";

/** Streams this browser's camera to ``/ws/camera<query>``, reconnecting with backoff, and hands
 * every server message to ``onMessage``. Off when ``stream`` is null or ``enabled`` is false. */
export function useCameraSocket(
  query: string, stream: MediaStream | null, enabled: boolean,
  onMessage?: (m: CameraServerMessage) => void, width = 960,
): UplinkState {
  const [state, setState] = useState<UplinkState>("off");
  const handler = useRef(onMessage);
  handler.current = onMessage;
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
      setState("connecting");
      cam = new CameraStream({
        url: wsUrl(`/ws/camera${query}`),
        stream,
        width,
        onMessage: (m) => {
          if (m.type === "welcome") {
            attempt = 0;
            setState("streaming");
          } else if (m.type === "error" && m.fatal) {
            setState("error");
          }
          handler.current?.(m);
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
  }, [query, stream, enabled, width]);
  return state;
}

/** Streams this browser's camera to the session's tag detector (``/ws/camera?session=``). */
export function useCameraUplink(sessionId: string, stream: MediaStream | null, enabled: boolean): UplinkState {
  return useCameraSocket(`?session=${encodeURIComponent(sessionId)}`, stream, enabled);
}
