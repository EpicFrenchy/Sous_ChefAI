import { create } from "zustand";
import { api } from "../api/client";
import type { components } from "../api/schema";

export type UserSettings = components["schemas"]["UserSettings"];

export const DEFAULT_SETTINGS: UserSettings = {
  voice: "en_US-joe-medium", voice_speed: 1, verbosity: "normal", readout: "on", units: "metric",
  recording_enabled: true, recording_storage: "local",
};

interface SettingsState {
  settings: UserSettings;
  loaded: boolean;
  load: () => Promise<void>;
  save: (patch: Partial<UserSettings>) => Promise<boolean>;
}

export const useSettings = create<SettingsState>((set, get) => ({
  settings: DEFAULT_SETTINGS,
  loaded: false,
  async load() {
    try {
      const { data } = await api.GET("/api/me/settings");
      set({ settings: data ?? get().settings, loaded: true });
    } catch {
      set({ loaded: true }); // offline: keep the defaults; the next sign-in loads them again
    }
  },
  async save(patch) {
    const next = { ...get().settings, ...patch };
    const prev = get().settings;
    set({ settings: next });
    const { data } = await api.PUT("/api/me/settings", { body: next });
    if (!data) set({ settings: prev });
    return !!data;
  },
}));
