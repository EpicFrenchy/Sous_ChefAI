import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { api } from "../../api/client";
import { formatDate, formatDuration } from "../../format";
import { downloadFile, extensionFor, getThumbnail, getVideo, safeFilename } from "../../media/library";
import { useRecordings, type Recording } from "../../state/recordings";
import { useToasts } from "../../state/toasts";
import { IconButton } from "../../ui/controls";
import { Icon } from "../../ui/Icon";
import { Menu } from "../../ui/Menu";

function useThumb(id: string): string | null {
  const [url, setUrl] = useState<string | null>(null);
  useEffect(() => {
    let alive = true;
    let made: string | null = null;
    void getThumbnail(id).then((b) => {
      if (alive && b) {
        made = URL.createObjectURL(b);
        setUrl(made);
      }
    });
    return () => {
      alive = false;
      if (made) URL.revokeObjectURL(made);
    };
  }, [id]);
  return url;
}

/** Download the local video, or the cloud copy if there is one. */
export async function downloadRecording(r: Recording, toast: (t: string, k?: "error") => void): Promise<void> {
  const name = `${safeFilename(r.name)}.${extensionFor(r.mime)}`;
  const local = await getVideo(r.id);
  if (local) return downloadFile(local, name);
  if (r.storage === "cloud") {
    const { data } = await api.GET("/api/me/recordings/{rid}/download-url", { params: { path: { rid: r.id } } });
    const url = (data as { url?: string } | undefined)?.url;
    if (url) return downloadFile(url, name);
  }
  toast("This video isn't on this device. Recordings stay on the device that made them unless cloud copy is on.", "error");
}

export function RecordingCard({ r }: { r: Recording }) {
  const nav = useNavigate();
  const thumb = useThumb(r.id);
  const remove = useRecordings((s) => s.remove);
  const show = useToasts((s) => s.show);
  const open = () => {
    if (r.session_id) nav(`/review/${r.session_id}?rec=${r.id}`);
  };
  return (
    <article className="rec-card card" aria-label={r.name}>
      <button type="button" className="thumb" onClick={open} disabled={!r.session_id} aria-label={`Open ${r.name}`}>
        {thumb ? <img src={thumb} alt="" /> : <span className="thumb-empty"><Icon name="camera" size={32} /></span>}
        <span className="duration" aria-hidden="true">{formatDuration(r.duration_s)}</span>
      </button>
      <div className="row rec-meta">
        <div className="grow">
          <h3 className="rec-name">{r.name}</h3>
          <p className="muted">{formatDate(r.created_at)} · {formatDuration(r.duration_s)}</p>
        </div>
        <IconButton icon="download" label={`Download ${r.name}`} onClick={() => void downloadRecording(r, show)} />
        <Menu label={`More for ${r.name}`} items={[
          { label: "View", onSelect: open },
          { label: "Performance notes", onSelect: () => { if (r.session_id) nav(`/review/${r.session_id}?rec=${r.id}#notes`); } },
          {
            label: "Delete", danger: true, onSelect: () => {
              if (confirm(`Delete "${r.name}"? This removes the video from this device.`)) {
                void remove(r.id).then((ok) => show(ok ? "Recording deleted" : "Couldn't delete it", ok ? "ok" : "error"));
              }
            },
          },
        ]} />
      </div>
    </article>
  );
}
