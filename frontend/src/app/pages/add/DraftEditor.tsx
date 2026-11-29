import { sentence } from "../../format";
import { Button, Chip, IconButton } from "../../ui/controls";
import { Icon } from "../../ui/Icon";
import {
  addIngredient, addStep, CATEGORIES, CONDITION_LABELS, confirmCondition, describeCondition, makeCondition, moveStep,
  removeIngredient, removeStep, setCondition, toggleCategory, updateIngredient, updateStepText,
  type ConditionKind, type DraftRecipe, type DraftWarning,
} from "./draft";

const KINDS = Object.keys(CONDITION_LABELS) as ConditionKind[];

function warningsFor(warnings: DraftWarning[], field: string, ref?: string) {
  return warnings.filter((w) => w.field === field && (ref === undefined ? !w.ref : w.ref === ref));
}

function InlineWarnings({ items }: { items: DraftWarning[] }) {
  if (!items.length) return null;
  return (
    <ul className="inline-warn">
      {items.map((w, i) => (
        <li key={i}><Icon name="alert" size={16} /> {w.message}</li>
      ))}
    </ul>
  );
}

/** Edit the imported draft: name, categories, numbers, ingredients, steps and how each step completes. */
export function DraftEditor({ draft, warnings, onChange }: { draft: DraftRecipe; warnings: DraftWarning[]; onChange: (r: DraftRecipe) => void }) {
  const general = warnings.filter((w) => !w.ref && w.field !== "ingredients" && w.code !== "auto_conditions");
  return (
    <div className="stack draft-editor">
      {general.length > 0 && (
        <div className="notice warn" role="note">
          <strong>Please check</strong>
          <ul>{general.map((w, i) => <li key={i}>{w.message}</li>)}</ul>
        </div>
      )}

      <div className="field">
        <label htmlFor="d-title">Recipe name</label>
        <input id="d-title" className="input" value={draft.title} onChange={(e) => onChange({ ...draft, title: e.target.value })} />
      </div>

      <fieldset className="field plain">
        <legend>Categories</legend>
        <div className="row wrap">
          {CATEGORIES.map((c) => (
            <Chip key={c} pressed={draft.categories.includes(c)} onClick={() => onChange(toggleCategory(draft, c))}>{sentence(c)}</Chip>
          ))}
        </div>
      </fieldset>

      <div className="row wrap">
        <div className="field">
          <label htmlFor="d-serv">Servings</label>
          <input id="d-serv" className="input narrow" type="number" min={1} value={draft.servings}
            onChange={(e) => onChange({ ...draft, servings: Number(e.target.value) })} />
        </div>
        <div className="field">
          <label htmlFor="d-time">Total time (minutes)</label>
          <input id="d-time" className="input narrow" type="number" min={0} value={draft.total_time_minutes}
            onChange={(e) => onChange({ ...draft, total_time_minutes: Number(e.target.value) })} />
        </div>
      </div>

      <section aria-labelledby="ing-h">
        <h3 id="ing-h">Ingredients</h3>
        <InlineWarnings items={warningsFor(warnings, "ingredients")} />
        <ul className="edit-list">
          {draft.ingredients.map((ing, k) => (
            <li key={ing.id} className="ing-row">
              <div className="row wrap">
                <input className="input qty" aria-label={`Amount for ingredient ${k + 1}`} inputMode="decimal"
                  value={ing.quantity ?? ""} onChange={(e) => onChange(updateIngredient(draft, ing.id, {
                    quantity: e.target.value === "" ? null : Number(e.target.value),
                  }))} />
                <input className="input unit" aria-label={`Unit for ingredient ${k + 1}`} value={ing.unit ?? ""}
                  onChange={(e) => onChange(updateIngredient(draft, ing.id, { unit: e.target.value || null }))} />
                <input className="input grow" aria-label={`Name of ingredient ${k + 1}`} value={ing.name}
                  onChange={(e) => onChange(updateIngredient(draft, ing.id, { name: e.target.value }))} />
                <span className="muted grams">{ing.grams != null ? `${Math.round(ing.grams)} g` : "— g"}</span>
                <IconButton icon="trash" label={`Remove ingredient ${ing.name || k + 1}`} onClick={() => onChange(removeIngredient(draft, ing.id))} />
              </div>
              <InlineWarnings items={warningsFor(warnings, "ingredients", ing.id)} />
            </li>
          ))}
        </ul>
        <Button icon="plus" onClick={() => onChange(addIngredient(draft))}>Add ingredient</Button>
      </section>

      <section aria-labelledby="steps-h">
        <h3 id="steps-h">Steps</h3>
        <ol className="edit-list">
          {draft.steps.map((s, k) => {
            const kind = (KINDS as string[]).includes(s.completion.kind) ? (s.completion.kind as ConditionKind) : null;
            return (
              <li key={s.id} className="step-row card">
                <div className="row">
                  <label className="grow" htmlFor={`st-${s.id}`}>Step {k + 1}</label>
                  <IconButton icon="up" label={`Move step ${k + 1} up`} disabled={k === 0} onClick={() => onChange(moveStep(draft, s.id, -1))} />
                  <IconButton icon="trash" label={`Remove step ${k + 1}`} onClick={() => onChange(removeStep(draft, s.id))} />
                </div>
                <textarea id={`st-${s.id}`} className="input" rows={2} value={s.instruction_text}
                  onChange={(e) => onChange(updateStepText(draft, s.id, e.target.value))} />
                <InlineWarnings items={warningsFor(warnings, "steps", s.id)} />
                <div className="row wrap cond">
                  <label htmlFor={`cond-${s.id}`} className="muted">Done when</label>
                  {kind ? (
                    <select id={`cond-${s.id}`} className="input" value={kind}
                      onChange={(e) => onChange(setCondition(draft, s.id, makeCondition(e.target.value as ConditionKind, s.completion)))}>
                      {KINDS.map((x) => <option key={x} value={x}>{CONDITION_LABELS[x]}</option>)}
                    </select>
                  ) : <span id={`cond-${s.id}`}>{describeCondition(s.completion)}</span>}
                  {s.completion.kind === "timer_elapsed" && (
                    <input className="input narrow" type="number" min={1} aria-label={`Timer minutes for step ${k + 1}`}
                      value={Math.round((s.completion.seconds ?? 0) / 60)}
                      onChange={(e) => onChange(setCondition(draft, s.id, { ...s.completion, seconds: Math.max(1, Number(e.target.value)) * 60 }))} />
                  )}
                  {s.completion.auto && (
                    <span className="auto-chip">
                      <span className="badge warn"><Icon name="alert" size={16} /> Auto-generated, please check</span>
                      <Button onClick={() => onChange(confirmCondition(draft, s.id))}>Looks right</Button>
                    </span>
                  )}
                </div>
              </li>
            );
          })}
        </ol>
        <Button icon="plus" onClick={() => onChange(addStep(draft))}>Add step</Button>
      </section>
    </div>
  );
}
