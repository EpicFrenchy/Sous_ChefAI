import { create } from "zustand";
import { apiEvents } from "../api/client";

interface OnlineState {
  online: boolean;
  set: (v: boolean) => void;
}

export const useOnline = create<OnlineState>((set) => ({
  online: typeof navigator === "undefined" ? true : navigator.onLine,
  set: (online) => set({ online }),
}));

if (typeof window !== "undefined") {
  window.addEventListener("online", () => useOnline.getState().set(true));
  window.addEventListener("offline", () => useOnline.getState().set(false));
}
apiEvents.onNetwork.add((ok) => useOnline.getState().set(ok));
