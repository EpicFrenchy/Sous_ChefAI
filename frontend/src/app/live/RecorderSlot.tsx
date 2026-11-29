import { useEffect, useState } from "react";
import { api } from "../api/client";
import type { Snapshot } from "./cookSocket";
import { RecorderBadge } from "./RecorderBadge";

/** The recorder in the live header (needs the recipe title for the recording's name). */
export function RecorderSlot({ sessionId, snap }: { sessionId: string; snap: Snapshot | null }) {
  const [title, setTitle] = useState<string | null>(null);
  useEffect(() => {
    void api.GET("/api/sessions/{sid}", { params: { path: { sid: sessionId } } }).then(({ data }) => setTitle(data?.recipe_title ?? "Recording"));
  }, [sessionId]);
  if (title === null) return null;
  return <RecorderBadge sessionId={sessionId} snap={snap} recipe={title} />;
}
