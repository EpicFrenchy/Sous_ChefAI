import { useEffect, useState, type FormEvent } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { api, errorMessage } from "../../api/client";
import { useAuth } from "../../state/auth";
import { useSettings } from "../../state/settings";
import { Button, IconButton } from "../../ui/controls";
import { Sheet } from "../../ui/Sheet";
import { TopBar } from "../../ui/TopBar";
import { clearLocalData, DataSection, PantrySection, RecordingSection, ScaleSection, ContainersLink, UnitsSection, VoiceSection } from "./sections";

const SECTIONS: [string, string][] = [
  ["voice", "Voice"], ["units", "Units"], ["scale", "Scale"], ["tags", "Containers"],
  ["pantry", "Pantry"], ["recording", "Recording"], ["data", "Your data"],
];

export function Settings() {
  const nav = useNavigate();
  const { hash } = useLocation();
  const { loaded, load } = useSettings();
  useEffect(() => {
    if (!loaded) void load();
  }, [loaded, load]);
  useEffect(() => {
    if (hash) setTimeout(() => document.getElementById(hash.slice(1))?.scrollIntoView(), 50);
  }, [hash]);
  return (
    <>
      <TopBar left={<IconButton icon="back" label="Home" onClick={() => nav("/")} />} />
      <main id="main" className="page settings">
        <h1>Settings</h1>
        <nav aria-label="Settings sections" className="row wrap section-nav">
          {SECTIONS.map(([id, label]) => <a key={id} href={`#${id}`} className="chip">{label}</a>)}
        </nav>
        <div className="stack">
          <VoiceSection />
          <UnitsSection />
          <ScaleSection />
          <ContainersLink />
          <PantrySection />
          <RecordingSection />
          <DataSection />
        </div>
      </main>
    </>
  );
}

export function Profile() {
  const nav = useNavigate();
  const { user, signOut } = useAuth();
  const [open, setOpen] = useState(false);
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function del(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError("");
    const { response, error: err } = await api.POST("/api/auth/delete-account", { body: { password } });
    setBusy(false);
    if (!response.ok) return setError(errorMessage(err, "Couldn't delete the account."));
    await clearLocalData();
    useAuth.getState().setUser(null);
    nav("/signup");
  }

  return (
    <>
      <TopBar left={<IconButton icon="back" label="Home" onClick={() => nav("/")} />} />
      <main id="main" className="page narrow-page stack">
        <h1>Profile</h1>
        <section className="card stack" aria-labelledby="acct-h">
          <h2 id="acct-h">Account</h2>
          <dl className="kv">
            <div><dt>Email</dt><dd>{user?.email}</dd></div>
            {user?.display_name && <div><dt>Name</dt><dd>{user.display_name}</dd></div>}
            {user?.is_admin && <div><dt>Role</dt><dd>Moderator</dd></div>}
          </dl>
          <div className="row wrap">
            <Button onClick={async () => { await signOut(); nav("/signin"); }}>Sign out</Button>
          </div>
        </section>
        <section className="card stack" aria-labelledby="del-h">
          <h2 id="del-h">Delete account</h2>
          <p className="muted">Deletes your account and everything in it: sessions, notes, recordings, pantry and tags. Recipes you added stay in the shared list without your name.</p>
          <div><Button variant="danger" onClick={() => setOpen(true)}>Delete account</Button></div>
        </section>
        <Sheet title="Delete your account?" open={open} onClose={() => setOpen(false)}>
          <form className="stack" onSubmit={del}>
            <p>This can't be undone. Enter your password to confirm.</p>
            <div className="field">
              <label htmlFor="del-pw">Password</label>
              <input id="del-pw" className="input" type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} />
            </div>
            {error && <p className="notice danger" role="alert">{error}</p>}
            <div className="row actions">
              <Button onClick={() => setOpen(false)}>Cancel</Button>
              <Button type="submit" variant="danger" disabled={!password || busy}>Delete my account</Button>
            </div>
          </form>
        </Sheet>
      </main>
    </>
  );
}
