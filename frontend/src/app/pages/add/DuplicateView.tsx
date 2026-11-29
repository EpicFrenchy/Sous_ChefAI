import { useEffect, useState } from "react";
import { api } from "../../api/client";
import type { components } from "../../api/schema";
import { Button } from "../../ui/controls";
import type { DraftRecipe } from "./draft";

export type CheckOut = components["schemas"]["CheckOut"];
type Detail = components["schemas"]["RecipeDetail"];

function IngredientList({ items }: { items: { name: string; quantity?: number | null; unit?: string | null }[] }) {
  return (
    <ul className="dup-ings">
      {items.map((i, k) => (
        <li key={k}>{[i.quantity ?? "", i.unit ?? "", i.name].filter((x) => x !== "").join(" ")}</li>
      ))}
    </ul>
  );
}

export interface DuplicateChoice {
  kind: "discard" | "add_anyway" | "variant";
  variantName?: string;
  variantOf?: string;
}

/** Side by side: the new recipe and the existing one it may duplicate, with the choices. */
export function DuplicateView({ draft, check, busy, error, onChoose }: {
  draft: DraftRecipe; check: CheckOut; busy: boolean; error: string; onChoose: (c: DuplicateChoice) => void;
}) {
  const match = check.matches[0];
  const [detail, setDetail] = useState<Detail | null>(null);
  const [different, setDifferent] = useState(false);
  const [name, setName] = useState("");
  const strong = check.outcome === "strong";

  useEffect(() => {
    if (!match) return;
    void api.GET("/api/recipes/{recipe_id}", { params: { path: { recipe_id: match.id } } }).then(({ data }) => setDetail(data ?? null));
  }, [match]);

  if (!match) return null;
  const removed = check.removed_words.length ? ` (we ignored “${check.removed_words.join("”, “")}”)` : "";
  return (
    <div className="stack">
      <div className={`notice ${strong ? "danger" : "warn"}`} role="alert">
        <strong>{strong ? "This recipe is already in the shared list." : "This might already be in the shared list."}</strong>
        <p>We read “{draft.title}” as “{check.canonical_name}”{removed}. {sentenceReason(match.reason)}</p>
      </div>
      <div className="dup-grid">
        <section className="card" aria-labelledby="dup-new">
          <h3 id="dup-new">Your recipe</h3>
          <p className="dup-title">{draft.title}</p>
          <IngredientList items={draft.ingredients} />
          <p className="muted">{draft.steps.length} steps</p>
        </section>
        <section className="card" aria-labelledby="dup-old">
          <h3 id="dup-old">Already in the list</h3>
          <p className="dup-title">{match.title}</p>
          {detail ? <IngredientList items={detail.ingredients} /> : <p className="muted">Loading…</p>}
          {detail && <p className="muted">{(detail.recipe as { steps?: unknown[] }).steps?.length ?? 0} steps</p>}
        </section>
      </div>

      <div className="stack">
        <label className="check">
          <input type="checkbox" checked={different} onChange={(e) => setDifferent(e.target.checked)} />
          It's genuinely different
        </label>
        {different && (
          <div className="field">
            <label htmlFor="variant-name">Distinguishing name (required)</label>
            <input id="variant-name" className="input" value={name} placeholder={`${match.title} (deep dish)`}
              aria-describedby="variant-help" onChange={(e) => setName(e.target.value)} />
            <span id="variant-help" className="muted">Say what's different, for example “deep dish” or “vegan”. Words like “easy” or “best” don't count.</span>
          </div>
        )}
        {error && <p className="notice danger" role="alert">{error}</p>}
        <div className="row wrap actions">
          <Button onClick={() => onChoose({ kind: "discard" })} disabled={busy}>Discard mine</Button>
          {!strong && !different && (
            <Button onClick={() => onChoose({ kind: "add_anyway" })} disabled={busy}>Add anyway</Button>
          )}
          {different && (
            <Button variant="primary" disabled={busy || !name.trim()}
              onClick={() => onChoose({ kind: "variant", variantName: name.trim(), variantOf: match.id })}>
              Add as a different recipe
            </Button>
          )}
        </div>
      </div>
    </div>
  );
}

function sentenceReason(reason: string): string {
  if (!reason) return "";
  const r = reason[0]!.toUpperCase() + reason.slice(1);
  return r.endsWith(".") ? r : `${r}.`;
}
