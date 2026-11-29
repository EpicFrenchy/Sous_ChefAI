import { create } from "zustand";
import { api } from "../api/client";
import type { components } from "../api/schema";
import { SYNC_INTERVAL_MS } from "../config";

export type RecipeCard = components["schemas"]["RecipeCard"];
export type SyncStatus = "idle" | "syncing" | "offline" | "error";

const CACHE_KEY = "recipes-cache-v1";

interface Cache {
  cursor: number;
  recipes: Record<string, RecipeCard>;
}

function loadCache(): Cache {
  try {
    const raw = localStorage.getItem(CACHE_KEY);
    if (raw) return JSON.parse(raw) as Cache;
  } catch {
    /* private mode or corrupt: start fresh */
  }
  return { cursor: 0, recipes: {} };
}

function saveCache(c: Cache): void {
  try {
    localStorage.setItem(CACHE_KEY, JSON.stringify(c));
  } catch {
    /* quota: the list just reloads next time */
  }
}

interface RecipesState extends Cache {
  status: SyncStatus;
  lastSynced: number | null;
  /** Pull every change since the cursor (pages until done). */
  sync: () => Promise<void>;
  /** Insert a recipe we just created, before the next poll sees it. */
  upsert: (r: RecipeCard) => void;
  reset: () => void;
}

export const useRecipes = create<RecipesState>((set, get) => ({
  ...loadCache(),
  status: "idle",
  lastSynced: null,
  async sync() {
    if (get().status === "syncing") return;
    if (typeof navigator !== "undefined" && navigator.onLine === false) {
      set({ status: "offline" });
      return;
    }
    set({ status: "syncing" });
    let { cursor } = get();
    const recipes = { ...get().recipes };
    for (let page = 0; page < 20; page++) {
      const { data, error, response } = await api.GET("/api/sync/recipes", { params: { query: { since: cursor } } });
      if (!data) {
        set({ status: response === undefined || !navigator.onLine ? "offline" : error ? "error" : "idle" });
        return;
      }
      for (const ch of data.changes) {
        if (ch.kind === "upsert" && ch.recipe) recipes[ch.recipe_id] = ch.recipe;
        else delete recipes[ch.recipe_id];
      }
      cursor = data.cursor;
      if (!data.more) break;
    }
    saveCache({ cursor, recipes });
    set({ cursor, recipes, status: "idle", lastSynced: Date.now() });
  },
  upsert(r) {
    const recipes = { ...get().recipes, [r.id]: r };
    saveCache({ cursor: get().cursor, recipes });
    set({ recipes });
  },
  reset() {
    saveCache({ cursor: 0, recipes: {} });
    set({ cursor: 0, recipes: {}, lastSynced: null, status: "idle" });
  },
}));

/** Sorted, filtered view of the shared list. */
export function filterRecipes(recipes: Record<string, RecipeCard>, q: string): RecipeCard[] {
  const needle = q.trim().toLowerCase();
  return Object.values(recipes)
    .filter((r) => !needle || r.title.toLowerCase().includes(needle) || r.tags.some((t) => t.toLowerCase().includes(needle)))
    .sort((a, b) => a.title.localeCompare(b.title));
}

/** Poll every SYNC_INTERVAL_MS, on focus and when the network comes back. Returns a stop function. */
export function startSyncLoop(interval = SYNC_INTERVAL_MS): () => void {
  const run = () => void useRecipes.getState().sync();
  run();
  const timer = setInterval(run, interval);
  const onVisible = () => document.visibilityState === "visible" && run();
  window.addEventListener("focus", run);
  window.addEventListener("online", run);
  document.addEventListener("visibilitychange", onVisible);
  return () => {
    clearInterval(timer);
    window.removeEventListener("focus", run);
    window.removeEventListener("online", run);
    document.removeEventListener("visibilitychange", onVisible);
  };
}
