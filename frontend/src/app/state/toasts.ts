import { create } from "zustand";

export interface Toast {
  id: number;
  text: string;
  kind: "info" | "error" | "ok";
}

interface ToastState {
  toasts: Toast[];
  show: (text: string, kind?: Toast["kind"]) => void;
  dismiss: (id: number) => void;
}

let next = 1;

export const useToasts = create<ToastState>((set, get) => ({
  toasts: [],
  show(text, kind = "info") {
    const id = next++;
    set({ toasts: [...get().toasts, { id, text, kind }].slice(-3) });
    setTimeout(() => get().dismiss(id), kind === "error" ? 8000 : 4000);
  },
  dismiss(id) {
    set({ toasts: get().toasts.filter((t) => t.id !== id) });
  },
}));
