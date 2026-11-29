// @vitest-environment jsdom
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { filterRecipes, useRecipes } from "../../state/recipes";
import { useRecordings } from "../../state/recordings";
import { card, fakeApi } from "../../test/fakeApi";
import { Home } from "./Home";

function setPhone(phone: boolean) {
  vi.stubGlobal("matchMedia", (q: string) => ({
    matches: phone && q.includes("max-width"), media: q, addEventListener() {}, removeEventListener() {},
  }));
}

beforeEach(() => {
  localStorage.clear();
  useRecipes.getState().reset();
  useRecordings.setState({ items: [], loaded: false });
});
afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("recipe sync", () => {
  it("applies upserts and deletes and keeps the cursor across pages", async () => {
    const pages: Record<string, unknown> = {
      "0": { changes: [{ change_id: 1, recipe_id: "a", kind: "upsert", recipe: card("a", "Apple pie") },
        { change_id: 2, recipe_id: "b", kind: "upsert", recipe: card("b", "Banana bread") }], cursor: 2, more: true },
      "2": { changes: [{ change_id: 3, recipe_id: "a", kind: "delete", recipe: null }], cursor: 3, more: false },
    };
    const calls = fakeApi({ "GET /api/sync/recipes": (u) => pages[u.searchParams.get("since") ?? "0"] });
    await useRecipes.getState().sync();
    const s = useRecipes.getState();
    expect(Object.keys(s.recipes)).toEqual(["b"]);
    expect(s.cursor).toBe(3);
    expect(s.status).toBe("idle");
    expect(calls).toEqual(["GET /api/sync/recipes?since=0", "GET /api/sync/recipes?since=2"]);
    expect(JSON.parse(localStorage.getItem("recipes-cache-v1")!).cursor).toBe(3);
  });

  it("filters by title and tag, sorted", () => {
    const r = { a: card("a", "Pancakes", { tags: ["breakfast"] }), b: card("b", "Apple pie"), c: card("c", "Waffles", { tags: ["breakfast"] }) };
    expect(filterRecipes(r, "").map((x) => x.title)).toEqual(["Apple pie", "Pancakes", "Waffles"]);
    expect(filterRecipes(r, "break").map((x) => x.title)).toEqual(["Pancakes", "Waffles"]);
  });
});

describe("home", () => {
  const routes = {
    "GET /api/sync/recipes": () => ({ changes: [{ change_id: 1, recipe_id: "a", kind: "upsert", recipe: card("a", "Apple pie") }], cursor: 1, more: false }),
    "GET /api/me/recordings": () => [{ id: "r1", name: "Apple pie, Sunday", created_at: "2026-11-01T10:00:00Z", duration_s: 1260,
      mime: "video/webm", size_bytes: 1000, session_id: "s1", storage: "local" }],
  };

  it("shows recordings, the shared recipe list with Add, and Record (tablet)", async () => {
    setPhone(false);
    fakeApi(routes);
    const onAdd = vi.fn();
    render(<MemoryRouter><Home addSheet={(open) => (open ? <p>{onAdd()}Add sheet open</p> : null)} /></MemoryRouter>);
    expect(screen.getByRole("heading", { name: "Past recordings" })).toBeInTheDocument();
    const rec = await screen.findByRole("article", { name: "Apple pie, Sunday" });
    expect(within(rec).getByText(/· 21:00/)).toBeInTheDocument();
    expect(within(rec).getByRole("button", { name: "Download Apple pie, Sunday" })).toBeInTheDocument();
    const list = screen.getByRole("list", { name: "Shared recipes" });
    expect(await within(list).findByRole("link", { name: /Apple pie/ })).toHaveAttribute("href", "/record/overview/a");
    expect(screen.getByRole("link", { name: "Record" })).toHaveAttribute("href", "/record");
    await userEvent.click(screen.getByRole("button", { name: "Add recipe" }));
    expect(screen.getByText("Add sheet open")).toBeInTheDocument();
  });

  it("filters the list by search", async () => {
    setPhone(false);
    fakeApi({ ...routes, "GET /api/sync/recipes": () => ({ changes: [
      { change_id: 1, recipe_id: "a", kind: "upsert", recipe: card("a", "Apple pie") },
      { change_id: 2, recipe_id: "b", kind: "upsert", recipe: card("b", "Pancakes") }], cursor: 2, more: false }) });
    render(<MemoryRouter><Home /></MemoryRouter>);
    await screen.findByRole("link", { name: /Pancakes/ });
    await userEvent.type(screen.getByLabelText("Search recipes"), "pan");
    expect(screen.queryByRole("link", { name: /Apple pie/ })).not.toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Search recipes"), "zzz");
    expect(screen.getByText("No matching recipes")).toBeInTheDocument();
  });

  it("uses tabs on phones with Record in the middle", async () => {
    setPhone(true);
    fakeApi(routes);
    render(<MemoryRouter><Home /></MemoryRouter>);
    expect(screen.getByRole("button", { name: "Recordings" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.queryByRole("heading", { name: "Recipes" })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Recipes" }));
    expect(screen.getByRole("heading", { name: "Recipes" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Record" })).toBeInTheDocument();
  });

  it("shows empty states", async () => {
    setPhone(false);
    fakeApi({ "GET /api/sync/recipes": () => ({ changes: [], cursor: 0, more: false }), "GET /api/me/recordings": () => [] });
    render(<MemoryRouter><Home /></MemoryRouter>);
    expect(await screen.findByText("No recordings yet")).toBeInTheDocument();
    expect(screen.getByText("No recipes yet")).toBeInTheDocument();
  });
});
