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

export const useAuth = create<AuthState>((set) => ({
  user: null,
  checked: false,
  async load() {
    const { data } = await api.GET("/api/auth/me");
    set({ user: data ?? null, checked: true });
  },
  setUser(user) {
    set({ user, checked: true });
  },
  async signOut() {
    await api.POST("/api/auth/logout");
    set({ user: null });
  },
}));

apiEvents.onUnauthorized.add(() => useAuth.getState().setUser(null));
