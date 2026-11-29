import { useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api } from "../../api/client";
import { formatMinutes, sentence } from "../../format";
import type { RecipeCard } from "../../state/recipes";
import { Chip, EmptyState, IconButton, Spinner } from "../../ui/controls";
import { Icon } from "../../ui/Icon";
import { TopBar } from "../../ui/TopBar";

type Filter = "dessert" | "savory" | "now";

/** Pick a recipe to cook: search, Dessert / Savory / Can make now, match % from the pantry. */
export function Picker() {
  const nav = useNavigate();
  const [q, setQ] = useState("");
  const [filters, setFilters] = useState<Set<Filter>>(new Set());
  const [items, setItems] = useState<RecipeCard[] | null>(null);
  const [error, setError] = useState(false);

  useEffect(() => {
    let alive = true;
    const category = filters.has("dessert") && !filters.has("savory") ? "dessert"
      : filters.has("savory") && !filters.has("dessert") ? "savory" : undefined;
    const t = setTimeout(async () => {
      const { data } = await api.GET("/api/recipes", {
        params: { query: { q: q.trim() || undefined, category, can_make: filters.has("now") ? "now" : undefined, limit: 100 } },
      });
      if (!alive) return;
      setError(!data);
      setItems(data ? [...data.items].sort((a, b) => (b.match_pct ?? 0) - (a.match_pct ?? 0) || a.title.localeCompare(b.title)) : []);
    }, 200);
    return () => {
      alive = false;
      clearTimeout(t);
    };
  }, [q, filters]);

  const toggle = (f: Filter) => setFilters((s) => {
    const n = new Set(s);
    if (n.has(f)) n.delete(f);
    else n.add(f);
    return n;
  });

  return (
    <>
      <TopBar left={<IconButton icon="back" label="Back to home" onClick={() => nav("/")} />} />
      <main id="main" className="page narrow-page stack">
        <h1>What are you cooking?</h1>
        <div className="search">
          <Icon name="search" size={20} />
          <label className="visually-hidden" htmlFor="pick-search">Search recipes</label>
          <input id="pick-search" className="input" type="search" placeholder="Search recipes" value={q} onChange={(e) => setQ(e.target.value)} />
        </div>
        <div className="row wrap" role="group" aria-label="Filters">
          <Chip pressed={filters.has("dessert")} onClick={() => toggle("dessert")}>Dessert</Chip>
          <Chip pressed={filters.has("savory")} onClick={() => toggle("savory")}>Savory</Chip>
          <Chip pressed={filters.has("now")} onClick={() => toggle("now")}>Can make now</Chip>
          <Link to="/settings#pantry" className="btn ghost">Edit pantry</Link>
        </div>
        {items === null && <Spinner />}
        {error && <p className="notice warn" role="alert">Couldn't load recipes. Check the connection and try again.</p>}
        {items?.length === 0 && !error && (
          <EmptyState title={filters.has("now") ? "Nothing you can make with your pantry yet" : "No matching recipes"}>
            {filters.has("now") ? "Add what you have in Settings → Pantry, or turn off Can make now." : "Try another word or filter."}
          </EmptyState>
        )}
        <ul className="pick-list">
          {items?.map((r) => (
            <li key={r.id}>
              <Link to={`/record/overview/${r.id}`} className="pick-item card">
                <span className="grow">
                  <span className="recipe-title">{r.title}</span>
                  <span className="muted">
                    {[r.categories[0] && sentence(r.categories[0]), formatMinutes(r.total_time_minutes), `Serves ${r.servings}`].filter(Boolean).join(" · ")}
                  </span>
                  {r.missing && r.missing.length > 0 && (
                    <span className="muted small">Missing: {r.missing.slice(0, 3).join(", ")}{r.missing.length > 3 ? ` and ${r.missing.length - 3} more` : ""}</span>
                  )}
                </span>
                {r.match_pct != null && (
                  <span className={`match ${r.match_pct === 100 ? "full" : ""}`} aria-label={`You have ${r.match_pct}% of the ingredients`}>
                    {r.match_pct}%
                  </span>
                )}
              </Link>
            </li>
          ))}
        </ul>
      </main>
    </>
  );
}
