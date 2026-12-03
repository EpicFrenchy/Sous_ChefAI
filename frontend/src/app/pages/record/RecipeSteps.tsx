// Every step of a recipe, in order, with its type, time and amount (overview and preview).
import { formatWeight } from "../../format";

export interface RecipeStepData {
  id: string;
  order: number;
  instruction_text: string;
  action_type?: string;
  ingredient_refs?: string[];
  completion?: Completion;
}
interface Completion {
  kind?: string;
  seconds?: number;
  max_seconds?: number | null;
  min_seconds?: number;
  children?: Completion[];
}
export interface RecipeIngredientData { id: string; name: string; grams?: number | null }
export interface RecipeData { steps?: RecipeStepData[]; ingredients?: RecipeIngredientData[] }

const LEGACY: Record<string, string> = { heat: "cook", prep: "setup", other: "finish" };
export const STEP_TYPE_LABEL: Record<string, string> = {
  setup: "Get ready", add: "Add", mix: "Mix", shape: "Shape", cook: "Cook", wait: "Wait", finish: "Finish",
};

/** "setup" | "add" | … (older recipes' heat / prep / other read as cook / setup / finish). */
export function stepType(s: RecipeStepData): string {
  const t = s.action_type ?? "finish";
  return LEGACY[t] ?? t;
}

function leaves(c: Completion | undefined): Completion[] {
  if (!c) return [];
  return c.children ? c.children.flatMap(leaves) : [c];
}

function minutes(s: number): string {
  if (s < 60) return `${Math.round(s)} s`;
  const m = s / 60;
  return `${Number.isInteger(m) ? m : m.toFixed(1)} min`;
}

/** The step's time: "9 to 11 min", "20 min", "about 2 min" (mixing), or null. */
export function stepTime(s: RecipeStepData): string | null {
  for (const l of leaves(s.completion)) {
    if (l.kind === "timer_elapsed" && l.seconds) {
      if (l.max_seconds && l.max_seconds > l.seconds && l.seconds % 60 === 0 && l.max_seconds % 60 === 0) {
        return `${l.seconds / 60} to ${l.max_seconds / 60} min`;
      }
      return minutes(l.seconds);
    }
  }
  for (const l of leaves(s.completion)) {
    if (l.kind === "mixing_done" && l.min_seconds) return `about ${minutes(l.min_seconds)}`;
  }
  return null;
}

/** Numbered steps with their type, time and weighed amount. */
export function RecipeSteps({ recipe, units, label = "Steps" }: { recipe: RecipeData; units: "metric" | "us"; label?: string }) {
  const steps = [...(recipe.steps ?? [])].sort((a, b) => a.order - b.order);
  const byId = new Map((recipe.ingredients ?? []).map((i) => [i.id, i]));
  return (
    <ol className="recipe-steps" aria-label={label}>
      {steps.map((s) => {
        const type = stepType(s);
        const time = stepTime(s);
        const grams = type === "add" ? (s.ingredient_refs ?? []).map((r) => byId.get(r)?.grams).find((g) => g != null) : null;
        return (
          <li key={s.id}>
            <span className="dot" aria-hidden="true">{s.order}</span>
            <span className="grow">{s.instruction_text}</span>
            <span className="row wrap step-facts">
              <span className={`badge type-${type}`}>{STEP_TYPE_LABEL[type] ?? type}</span>
              {time && <span className="badge">{time}</span>}
              {grams != null && <span className="badge">{formatWeight(grams, units)}</span>}
            </span>
          </li>
        );
      })}
    </ol>
  );
}
