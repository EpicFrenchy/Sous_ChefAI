import { useState, type FormEvent } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api, errorMessage } from "../api/client";
import { APP_NAME } from "../config";
import { useAuth } from "../state/auth";

export function AuthPage({ mode }: { mode: "signin" | "signup" }) {
  const nav = useNavigate();
  const setUser = useAuth((s) => s.setUser);
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const signup = mode === "signup";

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError("");
    const res = signup
      ? await api.POST("/api/auth/register", { body: { email, password, display_name: "" } })
      : await api.POST("/api/auth/login", { body: { email, password } });
    setBusy(false);
    if (res.data) {
      setUser(res.data);
      nav("/");
    } else {
      setError(errorMessage(res.error, signup ? "Couldn't create the account." : "Couldn't sign in."));
    }
  }

  return (
    <main id="main" className="page auth">
      <h1>{signup ? `Create your ${APP_NAME} account` : `Sign in to ${APP_NAME}`}</h1>
      <form className="card stack" onSubmit={submit} noValidate>
        <div className="field">
          <label htmlFor="email">Email</label>
          <input id="email" className="input" type="email" autoComplete="email" required value={email}
            onChange={(e) => setEmail(e.target.value)} />
        </div>
        <div className="field">
          <label htmlFor="password">Password</label>
          <input id="password" className="input" type="password" required minLength={signup ? 10 : 1}
            autoComplete={signup ? "new-password" : "current-password"} value={password}
            onChange={(e) => setPassword(e.target.value)} aria-describedby={signup ? "pw-help" : undefined} />
          {signup && <span id="pw-help" className="muted">At least 10 characters.</span>}
        </div>
        {error && <p role="alert" className="notice danger">{error}</p>}
        <button type="submit" className="btn primary" disabled={busy}>{signup ? "Create account" : "Sign in"}</button>
      </form>
      <p className="muted" style={{ marginTop: "var(--space-4)" }}>
        {signup ? <>Already have an account? <Link to="/signin">Sign in</Link></> : <>New here? <Link to="/signup">Create an account</Link></>}
      </p>
    </main>
  );
}
