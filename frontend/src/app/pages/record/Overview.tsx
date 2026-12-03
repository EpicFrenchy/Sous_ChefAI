import { useEffect, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { api } from "../../api/client";
import type { components } from "../../api/schema";
import { formatMinutes, formatWeight } from "../../format";
import { useSettings } from "../../state/settings";
import { Button, IconButton, Spinner } from "../../ui/controls";
import { Icon } from "../../ui/Icon";
import { TopBar } from "../../ui/TopBar";
import { RecipeSteps, type RecipeData } from "./RecipeSteps";

type Detail = components["schemas"]["RecipeDetail"];

function amount(i: { quantity?: number | null; unit?: string | null; grams?: number | null }, units: "metric" | "us"): string {
  const q = i.quantity != null ? `${+i.quantity.toFixed(2)}${i.unit ? ` ${i.unit}` : ""}` : "";
  const g = i.grams != null && (i.unit !== "g" || units === "us") ? ` (${formatWeight(i.grams, units)})` : "";
  return q + g;
}

/** Have / missing per ingredient, servings and time; Back or Continue to the setup check. */
export function Overview() {
  const { id = "" } = useParams();
  const nav = useNavigate();
  const [d, setD] = useState<Detail | null>(null);
  const [missing, setMissing] = useState(false);
  const units = useSettings((s) => s.settings.units);

  useEffect(() => {
    void api.GET("/api/recipes/{recipe_id}", { params: { path: { recipe_id: id } } }).then(({ data }) => {
      setD(data ?? null);
      setMissing(!data);
    });
  }, [id]);

  if (missing) {
    return (
      <>
        <TopBar />
        <main id="main" className="page"><h1>Recipe not found</h1><Link to="/record">Pick another recipe</Link></main>
      </>
    );
  }
  if (!d) return <><TopBar /><main id="main" className="page"><Spinner /></main></>;

  const have = d.ingredients.filter((i) => i.have).length;
  const recipe = d.recipe as RecipeData;
  const steps = recipe.steps?.length ?? 0;
  return (
    <>
      <TopBar left={<IconButton icon="back" label="Back to recipes" onClick={() => nav("/record")} />} />
      <main id="main" className="page narrow-page stack">
        <h1>{d.card.title}</h1>
        <div className="row wrap facts">
          <span className="badge"><Icon name="user" size={16} /> Serves {d.card.servings}</span>
          <span className="badge"><Icon name="timer" size={16} /> {formatMinutes(d.card.total_time_minutes)}</span>
          <span className="badge">{steps} steps</span>
          <span className={`badge ${have === d.ingredients.length ? "ok" : "warn"}`}>
            You have {have} of {d.ingredients.length}
          </span>
        </div>
        <section aria-labelledby="ov-ing" className="card">
          <h2 id="ov-ing">Ingredients</h2>
          <ul className="have-list">
            {d.ingredients.map((i, k) => (
              <li key={k} className={i.have ? "have" : "missing"}>
                <Icon name={i.have ? "check" : "x"} size={20} />
                <span className="grow">{i.name}</span>
                <span className="muted">{amount(i, units)}</span>
                <span className="visually-hidden">{i.have ? "You have this" : "Missing"}</span>
                {!i.have && <span className="badge warn" aria-hidden="true">Missing</span>}
              </li>
            ))}
          </ul>
          <p className="muted small">Based on your pantry. <Link to="/settings#pantry">Edit pantry</Link></p>
        </section>
        <section aria-labelledby="ov-steps" className="card">
          <h2 id="ov-steps">Steps</h2>
          <RecipeSteps recipe={recipe} units={units} />
        </section>
        {d.sources[0] && (
          <p className="muted small">
            Source: {(d.sources[0] as { url?: string; attribution?: string }).attribution || (d.sources[0] as { url?: string }).url || "imported"}
          </p>
        )}
        <div className="row actions bottom-actions">
          <Button onClick={() => nav("/record")}>Back</Button>
          <Button onClick={() => nav(`/record/preview/${id}`)}>Preview recipe</Button>
          <Button onClick={() => nav(`/record/setup/${id}?readout=on`)}>Read me the recipe</Button>
          <Button variant="primary" big onClick={() => nav(`/record/setup/${id}`)}>Continue</Button>
        </div>
      </main>
    </>
  );
}
