import { useEffect, useMemo, useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { api, errorMessage } from "../../api/client";
import type { components } from "../../api/schema";
import { useSettings } from "../../state/settings";
import { useToasts } from "../../state/toasts";
import { Button, Chip, IconButton } from "../../ui/controls";
import { Icon } from "../../ui/Icon";
import { Sheet } from "../../ui/Sheet";

type Tag = components["schemas"]["TagOut"];
type PantryItem = components["schemas"]["PantryOut"];

function Section({ id, title, children, intro }: { id: string; title: string; intro?: string; children: React.ReactNode }) {
  return (
    <section id={id} className="card stack settings-section" aria-labelledby={`${id}-h`}>
      <h2 id={`${id}-h`}>{title}</h2>
      {intro && <p className="muted">{intro}</p>}
      {children}
    </section>
  );
}

function Radio<T extends string>({ name, value, options, onChange, label }: {
  name: string; value: T; options: [T, string][]; onChange: (v: T) => void; label: string;
}) {
  return (
    <fieldset className="field plain">
      <legend>{label}</legend>
      <div role="radiogroup" className="row seg" aria-label={label}>
        {options.map(([v, text]) => (
          <label key={v} className={`seg-opt${value === v ? " on" : ""}`}>
            <input type="radio" name={name} checked={value === v} onChange={() => onChange(v)} /> {text}
          </label>
        ))}
      </div>
    </fieldset>
  );
}

function useSave() {
  const save = useSettings((s) => s.save);
  const toast = useToasts((s) => s.show);
  return async (patch: Parameters<typeof save>[0]) => {
    const ok = await save(patch);
    toast(ok ? "Saved" : "Couldn't save that setting", ok ? "ok" : "error");
  };
}

export function VoiceSection() {
  const s = useSettings((x) => x.settings);
  const save = useSave();
  const [voices, setVoices] = useState<{ id: string; label: string }[]>([]);
  const [speed, setSpeed] = useState(s.voice_speed);
  useEffect(() => setSpeed(s.voice_speed), [s.voice_speed]);
  useEffect(() => {
    void api.GET("/api/me/voices").then(({ data }) => setVoices((data ?? []) as { id: string; label: string }[]));
  }, []);
  return (
    <Section id="voice" title="Voice" intro="How the assistant speaks. Changes apply to your next session.">
      <div className="field">
        <label htmlFor="voice-sel">Voice</label>
        <select id="voice-sel" className="input" value={s.voice} onChange={(e) => void save({ voice: e.target.value as typeof s.voice })}>
          {(voices.length ? voices : [{ id: s.voice, label: s.voice }]).map((v) => <option key={v.id} value={v.id}>{v.label}</option>)}
        </select>
        <span className="muted small">Only voices licensed for use in a product are offered.</span>
      </div>
      <div className="field">
        <label htmlFor="voice-speed">Speaking speed: {speed.toFixed(2)}×</label>
        <input id="voice-speed" type="range" min={0.7} max={1.4} step={0.05} value={speed}
          onChange={(e) => setSpeed(Number(e.target.value))} onPointerUp={() => void save({ voice_speed: speed })}
          onKeyUp={() => void save({ voice_speed: speed })} />
      </div>
      <div className="row wrap">
        <a className="btn" href="/audio-check"><Icon name="mic" /> Test audio</a>
        <span className="muted small">Microphone, connection, speech recognition and the assistant's voice, step by step.</span>
      </div>
      <Radio name="verbosity" label="How much it says" value={s.verbosity} onChange={(v) => void save({ verbosity: v })}
        options={[["terse", "Brief"], ["normal", "Normal"], ["detailed", "Detailed"]]} />
      <Radio name="readout" label="Read recipe before cooking" value={s.readout} onChange={(v) => void save({ readout: v })}
        options={[["on", "On"], ["off", "Off"], ["ask", "Ask"]]} />
    </Section>
  );
}

export function UnitsSection() {
  const s = useSettings((x) => x.settings);
  const save = useSave();
  return (
    <Section id="units" title="Units" intro="Weights are always measured in grams; this changes how amounts are shown next to them.">
      <Radio name="units" label="Show amounts in" value={s.units} onChange={(v) => void save({ units: v })}
        options={[["metric", "Metric (g)"], ["us", "US (oz and g)"]]} />
    </Section>
  );
}

type WizardStep = "intro" | "tare" | "weight" | "done";

export function CalibrationWizard({ open, onClose }: { open: boolean; onClose: () => void }) {
  const [sim, setSim] = useState(true);
  const [step, setStep] = useState<WizardStep>("intro");
  const [grams, setGrams] = useState("500");
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [busy, setBusy] = useState(false);

  async function run(command: "tare" | "calibrate" | "info", next: WizardStep) {
    setBusy(true);
    setMsg(null);
    const { data, error } = await api.POST("/api/scale/command", {
      body: { command, sim, grams: command === "calibrate" ? Number(grams) : null },
    });
    setBusy(false);
    if (data?.ok) {
      setMsg({ ok: true, text: data.message });
      setStep(next);
    } else {
      setMsg({ ok: false, text: data?.message ?? errorMessage(error, "Couldn't reach the scale.") });
    }
  }

  function close() {
    setStep("intro");
    setMsg(null);
    onClose();
  }

  return (
    <Sheet title="Calibrate the scale" open={open} onClose={close}>
      <ol className="wizard-steps" aria-label="Progress">
        {(["intro", "tare", "weight", "done"] as WizardStep[]).map((x, i) => (
          <li key={x} aria-current={x === step ? "step" : undefined}>{i + 1}</li>
        ))}
      </ol>
      {step === "intro" && (
        <div className="stack">
          <p>Calibration teaches the scale what a known weight reads as. Do it once after building the scale, and again if readings drift.</p>
          <p className="muted">Let the scale warm up for 10–15 minutes first. You need something of known weight (a bag of sugar, a full water bottle you weighed, or calibration weights).</p>
          <label className="check"><input type="checkbox" checked={sim} onChange={(e) => setSim(e.target.checked)} /> Use the simulated scale (no hardware)</label>
          <Button variant="primary" onClick={() => setStep("tare")}>Start</Button>
        </div>
      )}
      {step === "tare" && (
        <div className="stack">
          <p><strong>Step 1.</strong> Remove everything from the platform and keep it still.</p>
          <Button variant="primary" onClick={() => void run("tare", "weight")} disabled={busy}>{busy ? "Zeroing…" : "Zero the scale"}</Button>
        </div>
      )}
      {step === "weight" && (
        <form className="stack" noValidate onSubmit={(e: FormEvent) => { e.preventDefault(); void run("calibrate", "done"); }}>
          <p><strong>Step 2.</strong> Put the known weight in the middle of the platform.</p>
          <div className="field">
            <label htmlFor="cal-g">Its weight in grams</label>
            <input id="cal-g" className="input narrow" type="number" min={50} max={20000} value={grams} onChange={(e) => setGrams(e.target.value)} />
          </div>
          <Button type="submit" variant="primary" disabled={busy || !(Number(grams) > 0)}>{busy ? "Measuring…" : "Save calibration"}</Button>
        </form>
      )}
      {step === "done" && (
        <div className="stack">
          <p className="notice ok"><Icon name="check" /> Done. Take the weight off. Check it by weighing something you know.</p>
          <Button variant="primary" onClick={close}>Close</Button>
        </div>
      )}
      {msg && <p className={`notice ${msg.ok ? "ok" : "danger"}`} role={msg.ok ? "status" : "alert"}>{msg.text}</p>}
    </Sheet>
  );
}

export function ScaleSection() {
  const [open, setOpen] = useState(false);
  return (
    <Section id="scale" title="Scale" intro="The scale connects over USB and is found automatically when a session starts.">
      <div className="row wrap">
        <Button icon="scale" onClick={() => setOpen(true)}>Calibrate the scale</Button>
      </div>
      <CalibrationWizard open={open} onClose={() => setOpen(false)} />
    </Section>
  );
}

/** Marker number -> ingredient editor (your tags override the built-in ones), and the print link. */
export function TagsSection({ onChange }: { onChange?: () => void } = {}) {
  const [tags, setTags] = useState<Tag[]>([]);
  const [marker, setMarker] = useState("");
  const [ingredient, setIngredient] = useState("");
  const [size, setSize] = useState("50");
  const [error, setError] = useState("");
  const toast = useToasts((s) => s.show);
  const load = () => {
    void api.GET("/api/me/container-tags").then(({ data }) => setTags(data ?? []));
    onChange?.();
  };
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(load, []);

  async function add(e: FormEvent) {
    e.preventDefault();
    setError("");
    const id = Number(marker);
    if (marker.trim() === "" || !Number.isInteger(id) || id < 0 || id > 49) return setError("Marker numbers go from 0 to 49.");
    if (!ingredient.trim()) return setError("Say what's in the container.");
    const { data, error: err } = await api.PUT("/api/me/container-tags/{marker_id}", {
      params: { path: { marker_id: id } }, body: { marker_id: id, ingredient: ingredient.trim(), label: "", tare_g: null },
    });
    if (!data) return setError(errorMessage(err, "Couldn't save the tag."));
    setMarker("");
    setIngredient("");
    toast(`Marker ${id} is now ${data.ingredient}`, "ok");
    load();
  }

  async function remove(t: Tag) {
    await api.DELETE("/api/me/container-tags/{marker_id}", { params: { path: { marker_id: t.marker_id } } });
    load();
  }

  const existing = tags.find((t) => t.marker_id === Number(marker) && marker.trim() !== "");
  return (
    <Section id="tags" title="Your container tags"
      intro="Print a tag, stick it on a container, and tell the app what's inside. The camera reads the tag when you hold the container up; nothing else identifies an ingredient.">
      {tags.length > 0 ? (
        <ul className="tag-table">
          {tags.sort((a, b) => a.marker_id - b.marker_id).map((t) => (
            <li key={t.id} className="row">
              <span className="marker-id">#{t.marker_id}</span>
              <span className="grow">{t.ingredient}</span>
              <IconButton icon="trash" label={`Remove marker ${t.marker_id} (${t.ingredient})`} onClick={() => void remove(t)} />
            </li>
          ))}
        </ul>
      ) : <p className="muted">No containers tagged yet.</p>}
      <form className="row wrap align-end" noValidate onSubmit={add}>
        <div className="field">
          <label htmlFor="tag-marker">Marker number</label>
          <input id="tag-marker" className="input narrow" type="number" min={0} max={49} value={marker} onChange={(e) => setMarker(e.target.value)} />
        </div>
        <div className="field grow">
          <label htmlFor="tag-ing">What's in it</label>
          <input id="tag-ing" className="input" value={ingredient} placeholder="all-purpose flour" onChange={(e) => setIngredient(e.target.value)} />
        </div>
        <Button type="submit" icon="plus">{existing ? "Replace tag" : "Add tag"}</Button>
      </form>
      {existing && <p className="notice warn small">Marker {existing.marker_id} is already {existing.ingredient}; saving replaces it.</p>}
      {error && <p className="notice danger" role="alert">{error}</p>}
      <div className="row wrap align-end">
        <div className="field">
          <label htmlFor="tag-size">Printed size</label>
          <select id="tag-size" className="input" value={size} onChange={(e) => setSize(e.target.value)}>
            <option value="40">40 mm (small jars)</option>
            <option value="50">50 mm (recommended)</option>
            <option value="70">70 mm (big tubs, far camera)</option>
          </select>
        </div>
        <a className="btn" href={`/api/markers.pdf?size_mm=${size}${tags.length ? "" : "&ids=0,1,2,3,4,5"}`} target="_blank" rel="noreferrer">
          <Icon name="download" /> Print markers (PDF)
        </a>
      </div>
      <p className="muted small">Print at 100% (“actual size”) on matte paper, at least 4 cm per side, and keep the white border around each tag.</p>
    </Section>
  );
}

/** The Settings entry that leads to the Containers page and the camera test. */
export function ContainersLink() {
  return (
    <Section id="tags" title="Containers"
      intro="Which printed tag is on which container. The camera identifies ingredients only from these tags.">
      <div className="row wrap">
        <Link className="btn" to="/settings/containers"><Icon name="tag" /> Manage containers and print tags</Link>
        <Link className="btn" to="/camera-test"><Icon name="camera" /> Test the camera</Link>
      </div>
    </Section>
  );
}

export function PantrySection() {
  const [items, setItems] = useState<PantryItem[]>([]);
  const [q, setQ] = useState("");
  const [staples, setStaples] = useState<string[]>([]);
  const [staple, setStaple] = useState("");
  const load = () => void api.GET("/api/me/pantry").then(({ data }) => setItems(data ?? []));
  useEffect(() => {
    load();
    void api.GET("/api/me/staples").then(({ data }) => setStaples(data?.staples ?? []));
  }, []);
  const shown = useMemo(() => items.filter((i) => i.name.toLowerCase().includes(q.trim().toLowerCase())).sort((a, b) => a.name.localeCompare(b.name)), [items, q]);
  const exists = items.some((i) => i.name.toLowerCase() === q.trim().toLowerCase());

  async function add(e: FormEvent) {
    e.preventDefault();
    if (!q.trim() || exists) return;
    await api.POST("/api/me/pantry", { body: { name: q.trim() } });
    setQ("");
    load();
  }

  async function saveStaples(next: string[]) {
    setStaples(next);
    await api.PUT("/api/me/staples", { body: { staples: next } });
  }

  return (
    <Section id="pantry" title="Pantry" intro="What you have at home. Recipes show how much of each you can make, and Can make now uses this list.">
      <form className="row" onSubmit={add}>
        <label className="visually-hidden" htmlFor="pantry-q">Search or add an ingredient</label>
        <input id="pantry-q" className="input grow" placeholder="Search or add, e.g. eggs" value={q} onChange={(e) => setQ(e.target.value)} />
        <Button type="submit" icon="plus" disabled={!q.trim() || exists}>Add</Button>
      </form>
      <ul className="pantry-list" aria-label="Pantry">
        {shown.map((i) => (
          <li key={i.id}>
            <span>{i.name}</span>
            <IconButton icon="x" label={`Remove ${i.name}`} onClick={async () => {
              await api.DELETE("/api/me/pantry/{item_id}", { params: { path: { item_id: i.id } } });
              load();
            }} />
          </li>
        ))}
      </ul>
      {items.length === 0 && <p className="muted">Your pantry is empty.</p>}
      <fieldset className="field plain">
        <legend>Staples (always counted as in stock)</legend>
        <div className="row wrap">
          {staples.map((s) => (
            <Chip key={s} pressed onClick={() => void saveStaples(staples.filter((x) => x !== s))} aria-label={`Remove staple ${s}`}>{s}</Chip>
          ))}
          <form className="row" onSubmit={(e) => {
            e.preventDefault();
            const v = staple.trim().toLowerCase();
            if (v && !staples.includes(v)) void saveStaples([...staples, v]);
            setStaple("");
          }}>
            <label className="visually-hidden" htmlFor="staple-add">Add a staple</label>
            <input id="staple-add" className="input narrow" placeholder="Add staple" value={staple} onChange={(e) => setStaple(e.target.value)} />
          </form>
        </div>
      </fieldset>
    </Section>
  );
}

export function RecordingSection() {
  const s = useSettings((x) => x.settings);
  const save = useSave();
  return (
    <Section id="recording" title="Recording">
      <label className="check">
        <input type="checkbox" checked={s.recording_enabled} onChange={(e) => void save({ recording_enabled: e.target.checked })} />
        Record video of my cooking sessions
      </label>
      <Radio name="storage" label="Where videos are kept" value={s.recording_storage} onChange={(v) => void save({ recording_storage: v })}
        options={[["local", "Only on this device"], ["cloud", "This device and a cloud copy"]]} />
      <div className="notice privacy">
        <strong>What this means</strong>
        <ul>
          <li><b>Only on this device:</b> videos are stored in this browser and never leave it. The server keeps the name, date and length so they show on Home. Clearing the browser's site data deletes the videos.</li>
          <li><b>Cloud copy:</b> after you save a recording, a copy is uploaded to this app's server through a private link that expires in 10 minutes. Only you can download it. Delete it any time from Home.</li>
          <li>Microphone audio is processed to understand commands and is not stored. Session logs (steps, weights, timings, no audio or video) are kept so your notes work.</li>
        </ul>
      </div>
    </Section>
  );
}

/** Remove every local copy (videos, thumbnails, chunks, caches) from this browser. */
export async function clearLocalData(): Promise<void> {
  try {
    localStorage.clear();
  } catch {
    /* ignore */
  }
  await new Promise<void>((resolve) => {
    if (typeof indexedDB === "undefined") return resolve();
    const r = indexedDB.deleteDatabase("sous-chef-media");
    r.onsuccess = r.onerror = r.onblocked = () => resolve();
  });
  try {
    const root = await navigator.storage?.getDirectory?.();
    await root?.removeEntry("recordings", { recursive: true });
  } catch {
    /* nothing stored there */
  }
}

export function DataSection() {
  const [open, setOpen] = useState(false);
  const [typed, setTyped] = useState("");
  const [busy, setBusy] = useState(false);
  const toast = useToasts((s) => s.show);
  return (
    <Section id="data" title="Your data">
      <div className="row wrap">
        <a className="btn" href="/api/me/export" download><Icon name="download" /> Export my data (zip)</a>
        <Button variant="danger" icon="trash" onClick={() => setOpen(true)}>Delete all my data</Button>
      </div>
      <p className="muted small">The export has your settings, pantry, tags, sessions, notes and logs as JSON. Videos are in this browser; download them from Home.</p>
      <Sheet title="Delete all my data?" open={open} onClose={() => setOpen(false)}>
        <div className="stack">
          <p>This deletes your sessions, notes, logs, recordings (here and any cloud copies), pantry, container tags and settings. Your account stays, and recipes you added stay in the shared list. This can't be undone.</p>
          <div className="field">
            <label htmlFor="del-confirm">Type DELETE to confirm</label>
            <input id="del-confirm" className="input" value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" />
          </div>
          <div className="row actions">
            <Button onClick={() => setOpen(false)}>Cancel</Button>
            <Button variant="danger" disabled={typed !== "DELETE" || busy} onClick={async () => {
              setBusy(true);
              const { response } = await api.POST("/api/me/delete-data");
              if (response.ok) await clearLocalData();
              setBusy(false);
              setOpen(false);
              setTyped("");
              toast(response.ok ? "Your data was deleted" : "Couldn't delete your data", response.ok ? "ok" : "error");
              if (response.ok) location.assign("/");
            }}>Delete everything</Button>
          </div>
        </div>
      </Sheet>
    </Section>
  );
}
