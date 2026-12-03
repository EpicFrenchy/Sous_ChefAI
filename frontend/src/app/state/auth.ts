import { create } from "zustand";
import { api, apiEvents } from "../api/client";
import type { components } from "../api/schema";

export type User = components["schemas"]["UserOut"];

interface AuthState {
  user: User | null;
  checked: boolean;
  load: () => Promise<void>;
  setUser: (u: User | null) => void;
  signOut: () => Promise<void>;
}

// Bumped on every explicit sign-in/out. The startup "who am I?" request can still be in flight
// when someone signs up or in; its (older) answer must not sign them out again.
let version = 0;

export const useAuth = create<AuthState>((set) => ({
  user: null,
  checked: false,
  async load() {
    const v = version;
    try {
      const { data } = await api.GET("/api/auth/me");
      if (v === version) set({ user: data ?? null, checked: true });
    } catch {
      if (v === version) set({ checked: true }); // offline: show sign-in, cached data stays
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
