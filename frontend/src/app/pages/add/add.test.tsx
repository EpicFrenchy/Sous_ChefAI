// @vitest-environment jsdom
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useRecipes } from "../../state/recipes";
import { card, fakeApi } from "../../test/fakeApi";
import { AddRecipeSheet } from "./AddRecipeSheet";
import {
  addStep, blockingProblems, confirmCondition, moveStep, removeIngredient, uncheckedAuto, updateIngredient, type DraftRecipe,
} from "./draft";

function draft(): DraftRecipe {
  return {
    id: "jemmas_apple_pie", title: "Jemma's Apple Pie", canonical_key: "jemmas_apple_pie", servings: 8, categories: ["dessert"],
    total_time_minutes: 90, active_time_minutes: 30, source: { kind: "url", url: "https://example.com/pie" },
    ingredients: [
      { id: "apples", name: "apples", quantity: 6, unit: "cups", grams: null },
      { id: "sugar", name: "sugar", quantity: 0.75, unit: "cup", grams: 148.5 },
    ],
    steps: [
      { id: "s1", order: 1, instruction_text: "Preheat oven to 425°F.", spoken_text: "Preheat oven to 425°F.", action_type: "setup",
        ingredient_refs: [], completion: { kind: "voice_confirm", auto: true } },
      { id: "s2", order: 2, instruction_text: "Toss apples with sugar.", spoken_text: "Toss apples with sugar.", action_type: "mix",
        ingredient_refs: ["apples", "sugar"], completion: { kind: "mixing_done", auto: true, min_seconds: 15, max_seconds: 90 } },
    ],
  };
}

const warnings = [
  { code: "unknown_density", message: "No density for “apples”; the scale can't check this amount.", field: "ingredients", ref: "apples" },
  { code: "auto_conditions", message: "2 steps have auto-generated conditions.", field: "steps", ref: "" },
];

describe("draft helpers", () => {
  it("edits keep the recipe consistent", () => {
    let r = draft();
    r = updateIngredient(r, "sugar", { quantity: 1 });
    expect(r.ingredients[1]!.grams).toBeNull(); // the server recomputes
    r = removeIngredient(r, "apples");
    expect(r.steps[1]!.ingredient_refs).toEqual(["sugar"]);
    r = moveStep(r, "s2", -1);
    expect(r.steps.map((s) => [s.id, s.order])).toEqual([["s2", 1], ["s1", 2]]);
    expect(uncheckedAuto(r)).toBe(2);
    r = confirmCondition(r, "s1");
    expect(uncheckedAuto(r)).toBe(1);
    r = addStep(r);
    expect(blockingProblems(r)).toEqual(["Every step needs text."]);
    expect(blockingProblems({ ...r, title: " " })).toContain("Give the recipe a name.");
  });
});

describe("add recipe sheet", () => {
  beforeEach(() => {
    localStorage.clear();
    useRecipes.getState().reset();
  });
  afterEach(() => vi.restoreAllMocks());

  async function importLink(routes: Parameters<typeof fakeApi>[0]) {
    const bodies: Record<string, unknown>[] = [];
    const calls = fakeApi({
      "POST /api/recipes/import/link": () => ({ recipe: draft(), warnings, method: "jsonld" }),
      "GET /api/sync/recipes": () => ({ changes: [], cursor: 0, more: false }),
      "GET /api/recipes/apple": () => ({ card: card("apple", "Apple Pie"), recipe: { steps: [1, 2, 3, 4] }, sources: [], variants: [],
        ingredients: [{ name: "apples", quantity: 900, unit: "g", grams: 900, have: false }] }),
      ...Object.fromEntries(Object.entries(routes).map(([k, h]) => [k, async (u: URL, req: Request) => {
        if (req.method === "POST") bodies.push(await req.clone().json());
        return h(u, req);
      }])),
    });
    const onClose = vi.fn();
    render(<AddRecipeSheet open onClose={onClose} />);
    await userEvent.type(screen.getByLabelText("Recipe link"), "https://example.com/pie");
    await userEvent.click(screen.getByRole("button", { name: "Import" }));
    await screen.findByRole("heading", { name: "Check the recipe" });
    return { bodies, calls, onClose };
  }

  it("imports, shows warnings and auto chips, and adds a new recipe", async () => {
    const { bodies } = await importLink({
      "POST /api/recipes/check": () => ({ outcome: "none", canonical_name: "Apple Pie", canonical_key: "apple_pie", removed_words: [], matches: [] }),
      "POST /api/recipes": () => new Response(JSON.stringify({ id: "new1", canonical_key: "x", canonical_name: "x", variant_of: null }), { status: 201 }),
      "GET /api/recipes/new1": () => ({ card: card("new1", "Jemma's Apple Pie"), recipe: {}, sources: [], variants: [], ingredients: [] }),
    });
    expect(screen.getByText(/No density for “apples”/)).toBeInTheDocument();
    expect(screen.getAllByText("Auto-generated, please check")).toHaveLength(2);
    await userEvent.click(screen.getAllByRole("button", { name: "Looks right" })[0]!);
    expect(screen.getAllByText("Auto-generated, please check")).toHaveLength(1);
    await userEvent.clear(screen.getByLabelText("Recipe name"));
    expect(screen.getByRole("button", { name: "Save to shared recipes" })).toBeDisabled();
    await userEvent.type(screen.getByLabelText("Recipe name"), "Jemma's Apple Pie");
    await userEvent.click(screen.getByRole("button", { name: "Save to shared recipes" }));
    expect(await screen.findByText(/is in the shared recipes/)).toBeInTheDocument();
    const commit = bodies.at(-1) as { decision: string; recipe: DraftRecipe };
    expect(commit.decision).toBe("add");
    expect(commit.recipe.steps[0]!.completion.auto).toBe(false);
    expect(useRecipes.getState().recipes.new1?.title).toBe("Jemma's Apple Pie");
  });

  it("strong duplicate: side by side, no add-anyway, variant needs a name", async () => {
    const dup = { outcome: "strong", canonical_name: "Apple Pie", canonical_key: "apple_pie", removed_words: ["jemma's"],
      matches: [{ id: "apple", title: "Apple Pie", canonical_name: "Apple Pie", outcome: "strong", reason: "same canonical name", name_score: 100, embedding_score: 1 }] };
    const { bodies } = await importLink({
      "POST /api/recipes/check": () => dup,
      "POST /api/recipes": () => new Response(JSON.stringify({ id: "v1", canonical_key: "apple_pie_deep_dish", canonical_name: "Apple Pie Deep Dish", variant_of: "apple" }), { status: 201 }),
      "GET /api/recipes/v1": () => ({ card: card("v1", "Apple Pie (deep dish)"), recipe: {}, sources: [], variants: [], ingredients: [] }),
    });
    await userEvent.click(screen.getByRole("button", { name: "Save to shared recipes" }));
    expect(await screen.findByText("This recipe is already in the shared list.")).toBeInTheDocument();
    expect(screen.getByText(/we ignored “jemma's”/)).toBeInTheDocument();
    const existing = screen.getByRole("region", { name: "Already in the list" });
    expect(await within(existing).findByText("900 g apples")).toBeInTheDocument();
    expect(within(screen.getByRole("region", { name: "Your recipe" })).getByText("6 cups apples")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Add anyway" })).not.toBeInTheDocument();
    await userEvent.click(screen.getByLabelText("It's genuinely different"));
    const add = screen.getByRole("button", { name: "Add as a different recipe" });
    expect(add).toBeDisabled();
    await userEvent.type(screen.getByLabelText("Distinguishing name (required)"), "Apple Pie (deep dish)");
    await userEvent.click(add);
    expect(await screen.findByText(/is in the shared recipes/)).toBeInTheDocument();
    expect(bodies.at(-1)).toMatchObject({ decision: "variant", variant_name: "Apple Pie (deep dish)", variant_of: "apple" });
  });

  it("ambiguous: add anyway acknowledges; discard closes", async () => {
    const amb = { outcome: "ambiguous", canonical_name: "Apple Pie", canonical_key: "apple_pie", removed_words: [],
      matches: [{ id: "apple", title: "Apple Pie", canonical_name: "Apple Pie", outcome: "ambiguous", reason: "similar name", name_score: 88, embedding_score: 0.8 }] };
    const { bodies } = await importLink({
      "POST /api/recipes/check": () => amb,
      "POST /api/recipes": () => new Response(JSON.stringify({ id: "n2", canonical_key: "k", canonical_name: "k", variant_of: null }), { status: 201 }),
      "GET /api/recipes/n2": () => ({ card: card("n2", "Jemma's Apple Pie"), recipe: {}, sources: [], variants: [], ingredients: [] }),
    });
    await userEvent.click(screen.getByRole("button", { name: "Save to shared recipes" }));
    expect(await screen.findByText("This might already be in the shared list.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Add anyway" }));
    await screen.findByText(/is in the shared recipes/);
    expect(bodies.at(-1)).toMatchObject({ decision: "add", acknowledge_ambiguous: true });
  });

  it("a commit that loses a race shows the duplicate view", async () => {
    const race = { outcome: "strong", canonical_name: "Apple Pie", canonical_key: "apple_pie", removed_words: [],
      matches: [{ id: "apple", title: "Apple Pie", canonical_name: "Apple Pie", outcome: "strong", reason: "added by someone else just now", name_score: 100, embedding_score: 1 }] };
    const { onClose } = await importLink({
      "POST /api/recipes/check": () => ({ outcome: "none", canonical_name: "Apple Pie", canonical_key: "apple_pie", removed_words: [], matches: [] }),
      "POST /api/recipes": () => new Response(JSON.stringify(race), { status: 409, headers: { "content-type": "application/json" } }),
    });
    await userEvent.click(screen.getByRole("button", { name: "Save to shared recipes" }));
    expect(await screen.findByText(/Added by someone else just now/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Discard mine" }));
    expect(onClose).toHaveBeenCalled();
  });

  it("shows import errors and keeps the link", async () => {
    fakeApi({ "POST /api/recipes/import/link": () => new Response(JSON.stringify({ detail: { code: "blocked_address", message: "That address isn't allowed." } }),
      { status: 422, headers: { "content-type": "application/json" } }) });
    render(<AddRecipeSheet open onClose={() => {}} />);
    await userEvent.type(screen.getByLabelText("Recipe link"), "http://10.0.0.1/x.y");
    await userEvent.click(screen.getByRole("button", { name: "Import" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("That address isn't allowed.");
    expect(screen.getByLabelText("Recipe link")).toHaveValue("http://10.0.0.1/x.y");
  });
});
