import { useState, type FormEvent } from "react";
import { api, errorMessage } from "../../api/client";
import { useRecipes } from "../../state/recipes";
import { useToasts } from "../../state/toasts";
import { Button, Spinner } from "../../ui/controls";
import { Icon } from "../../ui/Icon";
import { Sheet } from "../../ui/Sheet";
import { blockingProblems, finalize, uncheckedAuto, type DraftRecipe, type DraftWarning } from "./draft";
import { DraftEditor } from "./DraftEditor";
import { DuplicateView, type CheckOut, type DuplicateChoice } from "./DuplicateView";

type Stage =
  | { s: "choose" }
  | { s: "importing"; what: string }
  | { s: "edit" }
  | { s: "duplicate"; check: CheckOut }
  | { s: "done"; title: string };

type Source = "link" | "pdf";

/** Add a recipe: link or PDF -> import -> edit draft -> duplicate check -> commit to the shared list. */
export function AddRecipeSheet({ open, onClose }: { open: boolean; onClose: () => void }) {
  const [stage, setStage] = useState<Stage>({ s: "choose" });
  const [source, setSource] = useState<Source>("link");
  const [url, setUrl] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [draft, setDraft] = useState<DraftRecipe | null>(null);
  const [warnings, setWarnings] = useState<DraftWarning[]>([]);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const upsert = useRecipes((s) => s.upsert);
  const sync = useRecipes((s) => s.sync);
  const toast = useToasts((s) => s.show);

  function close() {
    onClose();
    setStage({ s: "choose" });
    setDraft(null);
    setWarnings([]);
    setError("");
    setUrl("");
    setFile(null);
  }

  async function runImport(e: FormEvent) {
    e.preventDefault();
    setError("");
    if (source === "link" && !/^https?:\/\/\S+\.\S+/.test(url.trim())) {
      setError("Paste a full link starting with https://");
      return;
    }
    if (source === "pdf" && !file) {
      setError("Choose a PDF file.");
      return;
    }
    setStage({ s: "importing", what: source === "link" ? "Reading the page" : "Reading the PDF" });
    const res = source === "link"
      ? await api.POST("/api/recipes/import/link", { body: { url: url.trim() } })
      : await api.POST("/api/recipes/import/pdf", {
        body: { file: file as unknown as string },
        bodySerializer: () => {
          const fd = new FormData();
          fd.append("file", file!);
          return fd;
        },
      });
    if (!res.data) {
      setError(errorMessage(res.error, "Couldn't import that. Check the link or try a PDF."));
      setStage({ s: "choose" });
      return;
    }
    setDraft(res.data.recipe as unknown as DraftRecipe);
    setWarnings(res.data.warnings);
    setStage({ s: "edit" });
  }

  async function committed(id: string, title: string) {
    const { data } = await api.GET("/api/recipes/{recipe_id}", { params: { path: { recipe_id: id } } });
    if (data) upsert(data.card);
    void sync();
    toast(`Added “${title}” to the shared recipes`, "ok");
    setStage({ s: "done", title });
  }

  async function commit(body: { decision?: "add" | "variant"; acknowledge_ambiguous?: boolean; variant_name?: string; variant_of?: string }) {
    if (!draft) return;
    setBusy(true);
    setError("");
    const recipe = finalize(draft);
    const res = await api.POST("/api/recipes", { body: { decision: "add", acknowledge_ambiguous: false, ...body, recipe: recipe as unknown as Record<string, unknown> } });
    setBusy(false);
    if (res.data) return committed(res.data.id, body.variant_name || recipe.title);
    if (res.response.status === 409) {
      setStage({ s: "duplicate", check: res.error as unknown as CheckOut });
      return;
    }
    setError(errorMessage(res.error, "Couldn't save the recipe."));
  }

  async function save() {
    if (!draft) return;
    setBusy(true);
    setError("");
    const res = await api.POST("/api/recipes/check", { body: { recipe: finalize(draft) as unknown as Record<string, unknown> } });
    setBusy(false);
    if (!res.data) {
      setError(errorMessage(res.error, "The recipe has a problem. Check the steps and amounts."));
      return;
    }
    if (res.data.outcome === "none") return commit({ decision: "add" });
    setStage({ s: "duplicate", check: res.data });
  }

  function choose(c: DuplicateChoice) {
    if (c.kind === "discard") {
      toast("Discarded. The existing recipe is still in the list.");
      close();
    } else if (c.kind === "add_anyway") {
      void commit({ decision: "add", acknowledge_ambiguous: true });
    } else {
      void commit({ decision: "variant", variant_name: c.variantName, variant_of: c.variantOf });
    }
  }

  const problems = draft ? blockingProblems(draft) : [];
  const auto = draft ? uncheckedAuto(draft) : 0;
  const title = stage.s === "edit" ? "Check the recipe" : stage.s === "duplicate" ? "Possible duplicate" : "Add recipe";

  return (
    <Sheet title={title} open={open} onClose={close} wide={stage.s === "edit" || stage.s === "duplicate"}>
      {stage.s === "choose" && (
        <form className="stack" onSubmit={runImport}>
          <div role="radiogroup" aria-label="Import from" className="row seg">
            <label className={`seg-opt${source === "link" ? " on" : ""}`}>
              <input type="radio" name="src" checked={source === "link"} onChange={() => setSource("link")} />
              <Icon name="link" /> Link
            </label>
            <label className={`seg-opt${source === "pdf" ? " on" : ""}`}>
              <input type="radio" name="src" checked={source === "pdf"} onChange={() => setSource("pdf")} />
              <Icon name="file" /> PDF
            </label>
          </div>
          {source === "link" ? (
            <div className="field">
              <label htmlFor="import-url">Recipe link</label>
              <input id="import-url" className="input" type="url" inputMode="url" placeholder="https://" value={url}
                onChange={(e) => setUrl(e.target.value)} autoFocus />
            </div>
          ) : (
            <div className="field">
              <label htmlFor="import-pdf">Recipe PDF (up to 10 MB)</label>
              <input id="import-pdf" className="input" type="file" accept="application/pdf,.pdf"
                onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
            </div>
          )}
          <p className="muted">We keep the ingredient list, rewrite the steps in short plain words and link back to the source.</p>
          {error && <p className="notice danger" role="alert">{error}</p>}
          <Button type="submit" variant="primary">Import</Button>
        </form>
      )}

      {stage.s === "importing" && (
        <div className="stack" style={{ alignItems: "center", padding: "var(--space-6)" }}>
          <Spinner label={stage.what} />
          <p className="muted">This takes a few seconds.</p>
        </div>
      )}

      {stage.s === "edit" && draft && (
        <>
          <DraftEditor draft={draft} warnings={warnings} onChange={setDraft} />
          <div className="sheet-footer stack">
            {auto > 0 && <p className="muted" role="status">{auto} step{auto > 1 ? "s have" : " has"} an auto-generated condition. Check them, or save as is.</p>}
            {problems.length > 0 && <ul className="notice warn">{problems.map((p) => <li key={p}>{p}</li>)}</ul>}
            {error && <p className="notice danger" role="alert">{error}</p>}
            <div className="row actions">
              <Button onClick={close}>Cancel</Button>
              <Button variant="primary" onClick={() => void save()} disabled={busy || problems.length > 0}>
                {busy ? "Checking…" : "Save to shared recipes"}
              </Button>
            </div>
          </div>
        </>
      )}

      {stage.s === "duplicate" && draft && (
        <DuplicateView draft={draft} check={stage.check} busy={busy} error={error} onChoose={choose} />
      )}

      {stage.s === "done" && (
        <div className="stack" style={{ alignItems: "center", textAlign: "center" }}>
          <p className="notice ok" role="status"><Icon name="check" /> “{stage.title}” is in the shared recipes. Everyone sees it after their next sync.</p>
          <Button variant="primary" onClick={close}>Done</Button>
        </div>
      )}
    </Sheet>
  );
}
