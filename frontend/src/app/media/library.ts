// Local recording library: the video blob and its thumbnail live in the browser (IndexedDB);
// the server only has metadata (name, duration, size) unless cloud upload is switched on.
import { idbDelete, idbGet, idbPut } from "./idb";

export async function getThumbnail(id: string): Promise<Blob | undefined> {
  try {
    return await idbGet<Blob>("thumbs", id);
  } catch {
    return undefined;
  }
}

export async function getVideo(id: string): Promise<Blob | undefined> {
  try {
    return await idbGet<Blob>("videos", id);
  } catch {
    return undefined;
  }
}

export async function saveLocal(id: string, video: Blob, thumb?: Blob): Promise<void> {
  await idbPut("videos", id, video);
  if (thumb) await idbPut("thumbs", id, thumb);
}

export async function deleteLocal(id: string): Promise<void> {
  await idbDelete("videos", id);
  await idbDelete("thumbs", id);
}

/** Trigger a browser download of a blob or URL. */
export function downloadFile(src: Blob | string, filename: string): void {
  const url = typeof src === "string" ? src : URL.createObjectURL(src);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.append(a);
  a.click();
  a.remove();
  if (typeof src !== "string") setTimeout(() => URL.revokeObjectURL(url), 10_000);
}

export function extensionFor(mime: string): string {
  return mime.includes("mp4") ? "mp4" : "webm";
}

export function safeFilename(name: string): string {
  return name.replace(/[^\w\- ]+/g, "").trim().replace(/\s+/g, "-").slice(0, 60) || "recording";
}
