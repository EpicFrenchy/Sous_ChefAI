import { useCallback, useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api } from "../../api/client";
import type { components } from "../../api/schema";
import { IconButton } from "../../ui/controls";
import { Icon } from "../../ui/Icon";
import { TopBar } from "../../ui/TopBar";
import { TagsSection } from "./sections";

type Effective = components["schemas"]["EffectiveTag"];

/** Settings → Containers: print tags, register them, and see what the camera will read. */
export function Containers() {
  const nav = useNavigate();
  const [eff, setEff] = useState<Effective[]>([]);
  const reload = useCallback(() => {
    void api.GET("/api/me/container-tags/effective").then(({ data }) => setEff(data ?? []));
  }, []);
  useEffect(reload, [reload]);
  return (
    <>
      <TopBar left={<IconButton icon="back" label="Back to settings" onClick={() => nav("/settings")} />} />
      <main id="main" className="page settings stack">
        <h1>Containers</h1>
        <ol className="card how-to">
          <li><strong>Print</strong> the tags below at 100% on matte paper, at least 4 cm per side. Keep the white border.</li>
          <li><strong>Stick</strong> one flat on the side of each container, facing out.</li>
          <li><strong>Register</strong> it here: tag number and what's inside.</li>
          <li><strong>Check</strong> it on the <Link to="/camera-test">camera test</Link>: hold the container up and look for its outline.</li>
        </ol>
        <TagsSection onChange={reload} />
        <section className="card stack" aria-labelledby="eff-h">
          <h2 id="eff-h">What the camera reads</h2>
          <p className="muted">Your tags first, then the app's built-in ones. A tag that isn't listed is ignored (you'll get a hint to register it).</p>
          {eff.length === 0 ? <p className="muted">No tags.</p> : (
            <ul className="tag-table" aria-label="Tags the camera reads">
              {eff.map((t) => (
                <li key={t.marker_id} className="row">
                  <span className="marker-id">#{t.marker_id}</span>
                  <span className="grow">{t.ingredient}</span>
                  <span className={`badge${t.source === "yours" ? " ok" : ""}`}>{t.source === "yours" ? "Yours" : "Built-in"}</span>
                </li>
              ))}
            </ul>
          )}
          <Link className="btn" to="/camera-test"><Icon name="camera" /> Test the camera</Link>
        </section>
      </main>
    </>
  );
}
