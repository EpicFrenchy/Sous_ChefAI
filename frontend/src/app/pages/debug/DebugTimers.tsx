import { useEffect, useState } from "react";
import { api } from "../../api/client";
import type { components } from "../../api/schema";
import { TopBar } from "../../ui/TopBar";

type SessionTimers = components["schemas"]["DebugSessionTimers"];

/** m:ss for the table (whole seconds, rounded down; never negative). */
export function clock(s: number): string {
  const t = Math.max(0, Math.floor(s));
  return `${Math.floor(t / 60)}:${String(t % 60).padStart(2, "0")}`;
}

/** Every timer of your live sessions, refreshed each second: id, step, duration, running time,
 *  remaining and state. For watching timers live while debugging. */
export function DebugTimers({ intervalMs = 1000 }: { intervalMs?: number }) {
  const [data, setData] = useState<SessionTimers[] | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    let alive = true;
    const load = async () => {
      const { data: d, error: e } = await api.GET("/api/debug/timers");
      if (!alive) return;
      if (e || !d) setError("Couldn't load the timers.");
      else { setError(""); setData(d); }
    };
    void load();
    const id = setInterval(() => void load(), intervalMs);
    return () => { alive = false; clearInterval(id); };
  }, [intervalMs]);

  return (
    <>
      <TopBar />
      <main id="main" className="page stack">
        <h1>Timers (debug)</h1>
        <p className="muted small">Refreshed every second from the engine. Running time counts only time spent running; pauses are excluded.</p>
        {error && <p role="alert" className="notice warn">{error}</p>}
        {data && data.length === 0 && <p>No cooking session is running.</p>}
        {data?.map((s) => (
          <section key={s.session_id} className="card" aria-label={`Session ${s.recipe}`}>
            <h2>{s.recipe}</h2>
            <p className="muted small">
              Session {s.session_id.slice(0, 8)} · step {s.step_id} · {s.status}{s.ended ? " (ended)" : ""} · {s.clock} clock
              {s.clock === "simulated" && (s.time_scale.speed !== 1 || s.time_scale.fast_timers) ? " · SIMULATED time" : ""}
            </p>
            {s.timers.length === 0 ? <p>No timers.</p> : (
              <table className="table">
                <thead><tr><th>Id</th><th>Step</th><th>Duration</th><th>Running</th><th>Remaining</th><th>State</th></tr></thead>
                <tbody>
                  {s.timers.map((t, k) => (
                    <tr key={`${t.id}-${k}`} data-state={t.state}>
                      <td><code>{t.id}</code> <span className="muted">{t.label}</span></td>
                      <td>{t.step_id ?? "—"}</td>
                      <td>{clock(t.duration_s)}</td>
                      <td>{clock(t.running_s)}</td>
                      <td>{clock(t.remaining_s)}</td>
                      <td><span className="badge">{t.state.replace("_", " ")}</span></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </section>
        ))}
      </main>
    </>
  );
}
