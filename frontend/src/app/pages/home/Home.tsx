import { useEffect, useState, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { startSyncLoop } from "../../state/recipes";
import { useRecordings } from "../../state/recordings";
import { EmptyState, Spinner } from "../../ui/controls";
import { Icon } from "../../ui/Icon";
import { TopBar } from "../../ui/TopBar";
import { PHONE_QUERY, useMediaQuery } from "../../ui/useMedia";
import { PendingBanner } from "./PendingBanner";
import { RecipesPanel } from "./RecipesPanel";
import { RecordingCard } from "./RecordingCard";

function Recordings() {
  const { items, loaded, load } = useRecordings();
  useEffect(() => {
    void load();
  }, [load]);
  return (
    <section className="recordings" aria-labelledby="rec-h">
      <h2 id="rec-h">Past recordings</h2>
      <PendingBanner />
      {!loaded && <Spinner />}
      {loaded && items.length === 0 && (
        <EmptyState title="No recordings yet">Press Record, pick a recipe and cook. Your sessions show up here.</EmptyState>
      )}
      <div className="rec-grid">
        {items.map((r) => <RecordingCard key={r.id} r={r} />)}
      </div>
    </section>
  );
}

function RecordButton() {
  return (
    <Link to="/record" className="btn primary big record-btn">
      <Icon name="record" /> Record
    </Link>
  );
}

type Tab = "recordings" | "recipes";

export type AddSheetSlot = (open: boolean, close: () => void) => ReactNode;

/** Home: recordings on the left, the shared recipe list on the right, Record at the bottom. Phones get tabs. */
export function Home({ addSheet }: { addSheet?: AddSheetSlot }) {
  const phone = useMediaQuery(PHONE_QUERY);
  const [tab, setTab] = useState<Tab>("recordings");
  const [adding, setAdding] = useState(false);
  useEffect(() => startSyncLoop(), []);

  const panel = <RecipesPanel onAdd={() => setAdding(true)} />;
  return (
    <>
      <TopBar />
      {phone ? (
        <main id="main" className="home phone">
          <div id="home-section">{tab === "recordings" ? <Recordings /> : panel}</div>
          <nav className="tabbar" aria-label="Home sections">
            <div className="tabs">
              <button type="button" className="tab" aria-pressed={tab === "recordings"} aria-controls="home-section"
                onClick={() => setTab("recordings")}>Recordings</button>
              <RecordButton />
              <button type="button" className="tab" aria-pressed={tab === "recipes"} aria-controls="home-section"
                onClick={() => setTab("recipes")}>Recipes</button>
            </div>
          </nav>
        </main>
      ) : (
        <main id="main" className="home">
          <Recordings />
          {panel}
          <div className="record-bar"><RecordButton /></div>
        </main>
      )}
      {addSheet?.(adding, () => setAdding(false))}
    </>
  );
}
