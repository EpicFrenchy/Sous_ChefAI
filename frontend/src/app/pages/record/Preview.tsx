// Preview recipe: every step (numbered, with type and time), the ingredients, and the exact
// read-out the assistant speaks before step 1 (the same server template).
import { useEffect, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { api } from "../../api/client";
import type { components } from "../../api/schema";
import { formatMinutes, formatWeight } from "../../format";
import { useSettings } from "../../state/settings";
import { Button, IconButton, Spinner } from "../../ui/controls";
import { TopBar } from "../../ui/TopBar";
import { RecipeSteps, type RecipeData } from "./RecipeSteps";

type Detail = components["schemas"]["RecipeDetail"];
type Readout = components["schemas"]["ReadoutOut"];

export function Preview() {
  const { id = "" } = useParams();
  const nav = useNavigate();
  const units = useSettings((s) => s.settings.units);
  const [d, setD] = useState<Detail | null>(null);
  const [readout, setReadout] = useState<Readout | null>(null);
  const [missing, setMissing] = useState(false);

  useEffect(() => {
    void api.GET("/api/recipes/{recipe_id}", { params: { path: { recipe_id: id } } }).then(({ data }) => {
      setD(data ?? null);
      setMissing(!data);
    });
    void api.GET("/api/recipes/{recipe_id}/readout", { params: { path: { recipe_id: id } } }).then(({ data }) => setReadout(data ?? null));
  }, [id]);

  if (missing) {
    return <><TopBar /><main id="main" className="page"><h1>Recipe not found</h1><Link to="/record">Pick another recipe</Link></main></>;
  }
  if (!d) return <><TopBar /><main id="main" className="page"><Spinner /></main></>;
  const recipe = d.recipe as RecipeData;
  return (
    <>
      <TopBar left={<IconButton icon="back" label="Back to the overview" onClick={() => nav(`/record/overview/${id}`)} />} />
      <main id="main" className="page narrow-page stack">
        <h1>Preview: {d.card.title}</h1>
        <p className="muted">{recipe.steps?.length ?? 0} steps · {formatMinutes(d.card.total_time_minutes)}</p>
        <section aria-labelledby="pv-ing" className="card">
          <h2 id="pv-ing">Ingredients</h2>
          <ul>
            {d.ingredients.map((i, k) => (
              <li key={k}>
                {i.name}
                {i.quantity != null && <span className="muted"> · {+i.quantity.toFixed(2)}{i.unit ? ` ${i.unit}` : ""}</span>}
                {i.grams != null && <span className="muted"> ({formatWeight(i.grams, units)})</span>}
              </li>
            ))}
          </ul>
        </section>
        <section aria-labelledby="pv-steps" className="card">
          <h2 id="pv-steps">Steps</h2>
          <RecipeSteps recipe={recipe} units={units} label="Preview steps" />
        </section>
        <section aria-labelledby="pv-read" className="card">
          <h2 id="pv-read">What the assistant reads out</h2>
          {readout ? (
            <>
              <p className="briefing-text">{readout.text}</p>
              <p className="muted small">About {Math.round(readout.estimated_s)} seconds. Change this in Settings → Voice.</p>
            </>
          ) : <Spinner />}
        </section>
        <div className="row actions bottom-actions">
          <Button onClick={() => nav(`/record/overview/${id}`)}>Back</Button>
          <Button variant="primary" big onClick={() => nav(`/record/setup/${id}?readout=on`)}>Read me the recipe</Button>
        </div>
      </main>
    </>
  );
}
