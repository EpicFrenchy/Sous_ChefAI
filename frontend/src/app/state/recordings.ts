import { create } from "zustand";
import { api } from "../api/client";
import type { components } from "../api/schema";
import { idbDelete } from "../media/idb";
import { deleteLocal } from "../media/library";

export type Recording = components["schemas"]["RecordingOut"];

interface RecordingsState {
  items: Recording[];
  loaded: boolean;
  load: () => Promise<void>;
  remove: (id: string) => Promise<boolean>;
  add: (r: Recording) => void;
}

export const useRecordings = create<RecordingsState>((set, get) => ({
  items: [],
  loaded: false,
  async load() {
    const { data } = await api.GET("/api/me/recordings");
    if (data) set({ items: [...data].sort((a, b) => b.created_at.localeCompare(a.created_at)), loaded: true });
    else set({ loaded: true });
  },
  async remove(id) {
    const { response } = await api.DELETE("/api/me/recordings/{rec_id}", { params: { path: { rec_id: id } } });
    if (!response.ok) return false;
    await deleteLocal(id);
    await idbDelete("meta", `saved:${id}`).catch(() => {});
    set({ items: get().items.filter((r) => r.id !== id) });
    return true;
  },
  add(r) {
    set({ items: [r, ...get().items.filter((x) => x.id !== r.id)] });
  },
}));
