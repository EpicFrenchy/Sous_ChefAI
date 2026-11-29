import { Component, type ErrorInfo, type ReactNode } from "react";
import { useOnline } from "../state/online";
import { useToasts } from "../state/toasts";
import { Icon } from "./Icon";

export function OfflineBanner() {
  const online = useOnline((s) => s.online);
  if (online) return null;
  return (
    <div role="status" className="notice warn row" style={{ borderRadius: 0, justifyContent: "center" }}>
      <Icon name="wifiOff" /> You're offline. Recipes you've opened stay available; changes sync when you're back.
    </div>
  );
}

export function Toasts() {
  const { toasts, dismiss } = useToasts();
  return (
    <div aria-live="polite" className="toasts">
      {toasts.map((t) => (
        <div key={t.id} className={`toast ${t.kind}`} role={t.kind === "error" ? "alert" : "status"}>
          <span className="grow">{t.text}</span>
          <button type="button" className="btn ghost icon-btn" aria-label="Dismiss" onClick={() => dismiss(t.id)}>
            <Icon name="x" size={18} />
          </button>
        </div>
      ))}
    </div>
  );
}

export class ErrorBoundary extends Component<{ children: ReactNode }, { error: Error | null }> {
  override state = { error: null as Error | null };

  static getDerivedStateFromError(error: Error) {
    return { error };
  }

  override componentDidCatch(error: Error, info: ErrorInfo) {
    console.error(error, info.componentStack);
  }

  override render() {
    if (!this.state.error) return this.props.children;
    return (
      <div className="page" role="alert">
        <h1>Something went wrong</h1>
        <p className="muted">The page hit an unexpected problem. Your recipes and recordings are safe.</p>
        <button type="button" className="btn primary" onClick={() => location.reload()}>Reload</button>
      </div>
    );
  }
}

export interface CaptionLine {
  t: number;
  who: "assistant" | "you";
  text: string;
}

/** Everything the assistant says (and what it heard) as on-screen captions. */
export function Captions({ lines, max = 8 }: { lines: CaptionLine[]; max?: number }) {
  const shown = lines.slice(-max);
  return (
    <ol className="captions" aria-label="Conversation" aria-live="polite">
      {shown.map((l, i) => (
        <li key={`${l.t}-${i}`} className={`caption ${l.who}`}>
          <span className="who">{l.who === "assistant" ? "Assistant" : "You"}</span>
          <span>{l.text}</span>
        </li>
      ))}
    </ol>
  );
}
