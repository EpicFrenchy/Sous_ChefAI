import { useEffect, useRef, type ReactNode } from "react";
import { IconButton } from "./controls";

/** A modal sheet (native <dialog>: focus trap, Escape to close, inert background). */
export function Sheet({ title, open, onClose, children, wide }: { title: string; open: boolean; onClose: () => void; children: ReactNode; wide?: boolean }) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const d = ref.current;
    if (!d) return;
    if (open && !d.open) d.showModal?.();
    if (!open && d.open) d.close?.();
  }, [open]);
  return (
    <dialog ref={ref} className={`sheet${wide ? " wide" : ""}`} aria-labelledby="sheet-title" onClose={onClose}
      onCancel={(e) => { e.preventDefault(); onClose(); }}>
      {open && (
        <div className="sheet-body">
          <div className="row" style={{ marginBottom: "var(--space-4)" }}>
            <h2 id="sheet-title" className="grow" style={{ margin: 0 }}>{title}</h2>
            <IconButton icon="x" label="Close" onClick={onClose} />
          </div>
          {children}
        </div>
      )}
    </dialog>
  );
}
