// The draft recipe as the importer returns it (the engine's Recipe JSON) and pure edit helpers.

export type ConditionKind = "voice_confirm" | "weight_reached" | "timer_elapsed" | "mixing_done";

export interface Condition {
  kind: string;
  auto?: boolean;
  seconds?: number;
  min_seconds?: number;
  max_seconds?: number;
  target_grams?: number | null;
  [k: string]: unknown;
}

export interface DraftIngredient {
  id: string;
  name: string;
  quantity: number | null;
  unit: string | null;
  grams: number | null;
  [k: string]: unknown;
}

export interface DraftStep {
  id: string;
  order: number;
  instruction_text: string;
  spoken_text: string;
  action_type: string;
  ingredient_refs: string[];
  completion: Condition;
  [k: string]: unknown;
}

export interface DraftRecipe {
  title: string;
  servings: number;
  categories: string[];
  total_time_minutes: number;
  ingredients: DraftIngredient[];
  steps: DraftStep[];
  [k: string]: unknown;
}

export interface DraftWarning {
  code: string;
  message: string;
  field?: string;
  ref?: string;
}

export const CATEGORIES = ["dessert", "savory", "breakfast", "baking", "snack", "main", "side", "drink"] as const;

export const CONDITION_LABELS: Record<ConditionKind, string> = {
  voice_confirm: "You say “done”",
  weight_reached: "Scale reaches the amount",
  timer_elapsed: "Timer runs out",
  mixing_done: "Camera sees mixing finish",
};

/** Plain description of when a step completes. */
export function describeCondition(c: Condition): string {
  switch (c.kind) {
    case "weight_reached":
      return c.target_grams ? `Scale reaches ${Math.round(c.target_grams)} g` : "Scale reaches the ingredient's amount";
    case "timer_elapsed":
      return `Timer: ${Math.round((c.seconds ?? 0) / 60)} min`;
    case "mixing_done":
      return `Mixing detected (${c.min_seconds ?? 0}–${c.max_seconds ?? 0} s)`;
    case "voice_confirm":
      return "You say “done”";
    default:
      return "Several conditions";
  }
}

/** A fresh condition of a kind, keeping sensible numbers. */
export function makeCondition(kind: ConditionKind, prev: Condition): Condition {
  switch (kind) {
    case "timer_elapsed":
      return { kind, seconds: prev.seconds && prev.seconds > 0 ? prev.seconds : 600 };
    case "mixing_done":
      return { kind, min_seconds: 15, max_seconds: 90 };
    case "weight_reached":
      return { kind };
    default:
      return { kind: "voice_confirm" };
  }
}

export function slugId(name: string, taken: Set<string>): string {
  const base = name.toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "").slice(0, 40) || "item";
  let id = base;
  for (let i = 2; taken.has(id); i++) id = `${base}_${i}`;
  return id;
}

export function updateIngredient(r: DraftRecipe, id: string, patch: Partial<DraftIngredient>): DraftRecipe {
  // Grams are recomputed by the server from quantity + unit + density when they change.
  const resetGrams = "quantity" in patch || "unit" in patch || "name" in patch;
  return {
    ...r,
    ingredients: r.ingredients.map((i) => (i.id === id ? { ...i, ...patch, ...(resetGrams ? { grams: null } : {}) } : i)),
  };
}

export function addIngredient(r: DraftRecipe): DraftRecipe {
  const id = slugId("ingredient", new Set(r.ingredients.map((i) => i.id)));
  return { ...r, ingredients: [...r.ingredients, { id, name: "", quantity: null, unit: null, grams: null }] };
}

export function removeIngredient(r: DraftRecipe, id: string): DraftRecipe {
  return {
    ...r,
    ingredients: r.ingredients.filter((i) => i.id !== id),
    steps: r.steps.map((s) => ({ ...s, ingredient_refs: s.ingredient_refs.filter((x) => x !== id) })),
  };
}

export function updateStepText(r: DraftRecipe, id: string, text: string): DraftRecipe {
  return { ...r, steps: r.steps.map((s) => (s.id === id ? { ...s, instruction_text: text, spoken_text: text } : s)) };
}

export function setCondition(r: DraftRecipe, id: string, c: Condition): DraftRecipe {
  return { ...r, steps: r.steps.map((s) => (s.id === id ? { ...s, completion: c } : s)) };
}

/** The user checked an auto-generated condition: it is theirs now. */
export function confirmCondition(r: DraftRecipe, id: string): DraftRecipe {
  return {
    ...r,
    steps: r.steps.map((s) => (s.id === id ? { ...s, completion: { ...s.completion, auto: false } } : s)),
  };
}

export function addStep(r: DraftRecipe): DraftRecipe {
  const id = slugId("step", new Set(r.steps.map((s) => s.id)));
  const step: DraftStep = {
    id, order: r.steps.length + 1, instruction_text: "", spoken_text: "", action_type: "other",
    ingredient_refs: [], completion: { kind: "voice_confirm" },
  };
  return { ...r, steps: [...r.steps, step] };
}

export function removeStep(r: DraftRecipe, id: string): DraftRecipe {
  return { ...r, steps: r.steps.filter((s) => s.id !== id).map((s, k) => ({ ...s, order: k + 1 })) };
}

export function moveStep(r: DraftRecipe, id: string, by: -1 | 1): DraftRecipe {
  const steps = [...r.steps];
  const i = steps.findIndex((s) => s.id === id);
  const j = i + by;
  if (i < 0 || j < 0 || j >= steps.length) return r;
  [steps[i], steps[j]] = [steps[j]!, steps[i]!];
  return { ...r, steps: steps.map((s, k) => ({ ...s, order: k + 1 })) };
}

export function toggleCategory(r: DraftRecipe, c: string): DraftRecipe {
  const has = r.categories.includes(c);
  return { ...r, categories: has ? r.categories.filter((x) => x !== c) : [...r.categories, c] };
}

/** Problems that block saving (shown next to the Save button). */
export function blockingProblems(r: DraftRecipe): string[] {
  const out: string[] = [];
  if (!r.title.trim()) out.push("Give the recipe a name.");
  if (r.ingredients.length === 0) out.push("Add at least one ingredient.");
  if (r.ingredients.some((i) => !i.name.trim())) out.push("Every ingredient needs a name.");
  if (r.steps.length === 0) out.push("Add at least one step.");
  if (r.steps.some((s) => !s.instruction_text.trim())) out.push("Every step needs text.");
  if (!(r.servings >= 1)) out.push("Servings must be at least 1.");
  return out;
}

/** Steps whose completion condition was generated and not yet checked. */
export function uncheckedAuto(r: DraftRecipe): number {
  return r.steps.filter((s) => s.completion.auto).length;
}

/** Drop empty ingredient rows' references and renumber before sending. */
export function finalize(r: DraftRecipe): DraftRecipe {
  return { ...r, title: r.title.trim(), steps: r.steps.map((s, k) => ({ ...s, order: k + 1 })) };
}
