import { create } from "zustand";
import { api, apiEvents } from "../api/client";
import type { components } from "../api/schema";

export type User = components["schemas"]["UserOut"];

interface AuthState {
  user: User | null;
  checked: boolean;
  /** The startup check got no answer in time: the server is up but not responding. */
  unreachable: boolean;
  load: () => Promise<void>;
  setUser: (u: User | null) => void;
  signOut: () => Promise<void>;
}

// Bumped on every explicit sign-in/out. The startup "who am I?" request can still be in flight
// when someone signs up or in; its (older) answer must not sign them out again.
let version = 0;

/** How long the startup "who am I?" check waits before saying the server isn't answering. */
export const AUTH_CHECK_TIMEOUT_MS = 10_000;

export const useAuth = create<AuthState>((set) => ({
  user: null,
  checked: false,
  unreachable: false,
  async load() {
    const v = version;
    set({ unreachable: false });
    // A server that accepts the connection but never answers (still starting, or stuck) would
    // otherwise leave the app on its spinner forever.
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), AUTH_CHECK_TIMEOUT_MS);
    try {
      const { data } = await api.GET("/api/auth/me", { signal: ctrl.signal });
      if (v === version) set({ user: data ?? null, checked: true });
    } catch {
      if (v !== version) return;
      if (ctrl.signal.aborted) set({ unreachable: true });
      else set({ checked: true }); // offline: show sign-in, cached data stays
    } finally {
      clearTimeout(timer);
    }
  },
  setUser(user) {
    version++;
    set({ user, checked: true });
  },
  async signOut() {
    await api.POST("/api/auth/logout");
    set({ user: null });
  },
}));

apiEvents.onUnauthorized.add(() => useAuth.getState().setUser(null));
