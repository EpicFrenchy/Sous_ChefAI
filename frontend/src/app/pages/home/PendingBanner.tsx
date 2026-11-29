import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { dropPending, pendingRecordings, type PendingMeta } from "../../media/recorder";
import { deleteLocal } from "../../media/library";
import { useRecorder } from "../../state/recorder";
import { Button } from "../../ui/controls";

/** Unsaved or interrupted recordings (tab closed, app backgrounded, crash): recover or discard. */
export function PendingBanner() {
  const [items, setItems] = useState<PendingMeta[]>([]);
  const recover = useRecorder((s) => s.recover);
  const active = useRecorder((s) => s.sessionId);
  const nav = useNavigate();

  useEffect(() => {
    void pendingRecordings().then((all) => setItems(all.filter((m) => !m.id.startsWith("saved:") && m.id !== active)));
  }, [active]);

  if (!items.length) return null;
  return (
    <div className="stack pending">
      {items.map((m) => (
        <div key={m.id} className="notice warn row wrap" role="status">
          <span className="grow">
            {m.state === "finished" ? "Unsaved recording" : "A recording was interrupted"}: {m.recipe}, {new Date(m.startedAt).toLocaleString()}.
          </span>
          <Button onClick={async () => {
            if (m.state !== "finished") await recover(m);
            nav(`/review/${m.sessionId}`);
          }}>{m.state === "finished" ? "Review" : "Recover"}</Button>
          <Button variant="ghost" onClick={async () => {
            await dropPending(m.id);
            await deleteLocal(`pending:${m.id}`);
            setItems((x) => x.filter((y) => y.id !== m.id));
          }}>Discard</Button>
        </div>
      ))}
    </div>
  );
}
