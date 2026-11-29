// A tiny promise wrapper over IndexedDB (one database, a few object stores).
const DB_NAME = "sous-chef-media";
const VERSION = 1;
export const STORES = ["thumbs", "videos", "chunks", "meta"] as const;
export type StoreName = (typeof STORES)[number];

let dbp: Promise<IDBDatabase> | null = null;

export function idbAvailable(): boolean {
  return typeof indexedDB !== "undefined";
}

function open(): Promise<IDBDatabase> {
  dbp ??= new Promise((resolve, reject) => {
    const req = indexedDB.open(DB_NAME, VERSION);
    req.onupgradeneeded = () => {
      for (const s of STORES) if (!req.result.objectStoreNames.contains(s)) req.result.createObjectStore(s);
    };
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  });
  return dbp;
}

function wrap<T>(req: IDBRequest<T>): Promise<T> {
  return new Promise((resolve, reject) => {
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  });
}

export async function idbGet<T>(store: StoreName, key: IDBValidKey): Promise<T | undefined> {
  if (!idbAvailable()) return undefined;
  const db = await open();
  return wrap(db.transaction(store).objectStore(store).get(key)) as Promise<T | undefined>;
}

export async function idbPut(store: StoreName, key: IDBValidKey, value: unknown): Promise<void> {
  const db = await open();
  await wrap(db.transaction(store, "readwrite").objectStore(store).put(value, key));
}

export async function idbDelete(store: StoreName, key: IDBValidKey | IDBKeyRange): Promise<void> {
  if (!idbAvailable()) return;
  const db = await open();
  await wrap(db.transaction(store, "readwrite").objectStore(store).delete(key));
}

export async function idbKeys(store: StoreName, range?: IDBKeyRange): Promise<IDBValidKey[]> {
  if (!idbAvailable()) return [];
  const db = await open();
  return wrap(db.transaction(store).objectStore(store).getAllKeys(range));
}
