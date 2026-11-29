// Recording chunks are written as they arrive (1 s each), so a crash or a closed tab loses at
// most a second. OPFS when the browser has it, IndexedDB otherwise.
import { idbAvailable, idbDelete, idbGet, idbKeys, idbPut } from "./idb";

export interface ChunkStore {
  readonly kind: "opfs" | "indexeddb" | "memory";
  put(id: string, seq: number, blob: Blob): Promise<void>;
  assemble(id: string, mime: string): Promise<Blob>;
  drop(id: string): Promise<void>;
}

const pad = (n: number) => String(n).padStart(6, "0");

class OpfsChunks implements ChunkStore {
  readonly kind = "opfs" as const;
  private async dir(id: string, create: boolean): Promise<FileSystemDirectoryHandle> {
    const root = await navigator.storage.getDirectory();
    const recs = await root.getDirectoryHandle("recordings", { create: true });
    return recs.getDirectoryHandle(id, { create });
  }
  async put(id: string, seq: number, blob: Blob): Promise<void> {
    const f = await (await this.dir(id, true)).getFileHandle(`${pad(seq)}.part`, { create: true });
    const w = await f.createWritable();
    await w.write(blob);
    await w.close();
  }
  async assemble(id: string, mime: string): Promise<Blob> {
    const d = await this.dir(id, false);
    const names: string[] = [];
    for await (const name of (d as unknown as { keys(): AsyncIterable<string> }).keys()) names.push(name);
    names.sort();
    // Copy the bytes: a Blob built from File handles still points at the chunk files, which are
    // deleted once the video is stored.
    const parts = await Promise.all(names.map(async (n) => (await (await d.getFileHandle(n)).getFile()).arrayBuffer()));
    return new Blob(parts, { type: mime });
  }
  async drop(id: string): Promise<void> {
    const root = await navigator.storage.getDirectory();
    const recs = await root.getDirectoryHandle("recordings", { create: true });
    await recs.removeEntry(id, { recursive: true }).catch(() => {});
  }
}

class IdbChunks implements ChunkStore {
  readonly kind = "indexeddb" as const;
  async put(id: string, seq: number, blob: Blob): Promise<void> {
    await idbPut("chunks", `${id}:${pad(seq)}`, blob);
  }
  private range(id: string) {
    return IDBKeyRange.bound(`${id}:`, `${id}:￿`);
  }
  async assemble(id: string, mime: string): Promise<Blob> {
    const keys = (await idbKeys("chunks", this.range(id))).map(String).sort();
    const parts = await Promise.all(keys.map((k) => idbGet<Blob>("chunks", k)));
    return new Blob(parts.filter((p): p is Blob => !!p), { type: mime });
  }
  async drop(id: string): Promise<void> {
    await idbDelete("chunks", this.range(id));
  }
}

/** In-memory fallback (private windows without storage): nothing survives a reload. */
export class MemoryChunks implements ChunkStore {
  readonly kind = "memory" as const;
  private data = new Map<string, Blob[]>();
  async put(id: string, seq: number, blob: Blob): Promise<void> {
    const arr = this.data.get(id) ?? [];
    arr[seq] = blob;
    this.data.set(id, arr);
  }
  async assemble(id: string, mime: string): Promise<Blob> {
    return new Blob((this.data.get(id) ?? []).filter(Boolean), { type: mime });
  }
  async drop(id: string): Promise<void> {
    this.data.delete(id);
  }
}

export function chunkStore(): ChunkStore {
  if (typeof navigator !== "undefined" && typeof navigator.storage?.getDirectory === "function") {
    const w = globalThis as { FileSystemFileHandle?: { prototype: { createWritable?: unknown } } };
    if (w.FileSystemFileHandle?.prototype.createWritable) return new OpfsChunks();
  }
  if (idbAvailable()) return new IdbChunks();
  return new MemoryChunks();
}
