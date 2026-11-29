import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { formatMinutes, sentence, timeAgo } from "../../format";
import { filterRecipes, useRecipes } from "../../state/recipes";
import { Button, EmptyState } from "../../ui/controls";
import { Icon } from "../../ui/Icon";

export function SyncIndicator() {
  const { status, lastSynced, sync } = useRecipes();
  const text = status === "syncing" ? "Syncing…"
    : status === "offline" ? "Offline, showing saved list"
    : status === "error" ? "Couldn't sync"
    : lastSynced ? `Synced ${timeAgo(lastSynced)}` : "Not synced yet";
  return (
    <button type="button" className={`sync ${status}`} onClick={() => void sync()} title="Sync now">
      <Icon name={status === "offline" ? "wifiOff" : "sync"} size={18} />
      <span role="status">{text}</span>
      <span className="visually-hidden">, sync now</span>
    </button>
  );
}

export function RecipesPanel({ onAdd }: { onAdd: () => void }) {
  const recipes = useRecipes((s) => s.recipes);
  const [q, setQ] = useState("");
  const list = useMemo(() => filterRecipes(recipes, q), [recipes, q]);
  return (
    <section className="recipes-panel card" aria-labelledby="recipes-h">
      <div className="row">
        <h2 id="recipes-h" className="grow">Recipes</h2>
        <SyncIndicator />
      </div>
      <label className="visually-hidden" htmlFor="recipe-search">Search recipes</label>
      <div className="search">
        <Icon name="search" size={20} />
        <input id="recipe-search" className="input" type="search" placeholder="Search recipes" value={q}
          onChange={(e) => setQ(e.target.value)} />
      </div>
      <ul className="recipe-list" aria-label="Shared recipes">
        {list.map((r) => (
          <li key={r.id}>
            <Link to={`/record/overview/${r.id}`} className="recipe-item">
              <span className="grow">
                <span className="recipe-title">{r.title}</span>
                <span className="muted">
                  {[r.categories[0] && sentence(r.categories[0]), formatMinutes(r.total_time_minutes), `${r.ingredient_count} ingredients`].filter(Boolean).join(" · ")}
                </span>
              </span>
              <Icon name="back" size={20} />
            </Link>
          </li>
        ))}
      </ul>
      {list.length === 0 && (
        <EmptyState title={q ? "No matching recipes" : "No recipes yet"}>
          {q ? "Try another word, or add the recipe." : "Add one from a link or a PDF. Everyone using the app sees it."}
        </EmptyState>
      )}
      <Button icon="plus" onClick={onAdd} className="add-recipe">Add recipe</Button>
    </section>
  );
}
