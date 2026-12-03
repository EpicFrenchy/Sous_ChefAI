import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { firstFailure, runAudioCheck, STEP_LABELS, type CheckEnv, type StepId, type StepState, type StepStatus } from "../../audio/check";
import { playTestTone, realEnv } from "../../audio/env";
import { Button, IconButton } from "../../ui/controls";
import { Icon, type IconName } from "../../ui/Icon";
import { TopBar } from "../../ui/TopBar";

const ICON: Record<StepStatus, IconName> = { waiting: "timer", running: "sync", pass: "check", fail: "alert", skip: "next" };
const WORD: Record<StepStatus, string> = { waiting: "Waiting", running: "Running", pass: "Passed", fail: "Failed", skip: "Skipped" };

function initial(): StepState[] {
  return (Object.keys(STEP_LABELS) as StepId[]).map((id) => ({ id, label: STEP_LABELS[id], status: "waiting", detail: "", fix: "" }));
}

export function report(steps: StepState[]): string {
  return [
    `Audio check, ${new Date().toLocaleString()}, ${navigator.userAgent}`,
    ...steps.map((s, i) => `${i + 1}. ${WORD[s.status].toUpperCase()} ${s.label}${s.detail ? `: ${s.detail}` : ""}${s.fix ? `\n   Fix: ${s.fix}` : ""}`),
  ].join("\n");
}

/** Step-by-step test of the voice path: mic permission → level → WebSocket → models → STT → TTS → playback. */
export function AudioCheck({ env }: { env?: (askHeard: () => Promise<boolean>) => CheckEnv }) {
  const nav = useNavigate();
  const [steps, setSteps] = useState<StepState[]>(initial);
  const [running, setRunning] = useState(false);
  const [done, setDone] = useState(false);
  const [asking, setAsking] = useState(false);
  const [tone, setTone] = useState("");
  const answer = useRef<((v: boolean) => void) | null>(null);
  const live = useRef<HTMLParagraphElement>(null);

  useEffect(() => {
    const f = firstFailure(steps);
    if (done && live.current) live.current.focus();
    if (done) document.title = f ? "Audio check: failed" : "Audio check: passed";
  }, [done, steps]);

  async function start() {
    setRunning(true);
    setDone(false);
    setSteps(initial());
    const ask = () => new Promise<boolean>((resolve) => {
      answer.current = resolve;
      setAsking(true);
    });
    await runAudioCheck((env ?? realEnv)(ask), setSteps);
    setAsking(false);
    setRunning(false);
    setDone(true);
  }

  function reply(v: boolean) {
    setAsking(false);
    answer.current?.(v);
    answer.current = null;
  }

  const fail = firstFailure(steps);
  return (
    <>
      <TopBar left={<IconButton icon="back" label="Back" onClick={() => nav(-1)} />} />
      <main id="main" className="page narrow-page stack audio-check">
        <h1>Audio check</h1>
        <p className="muted">
          Tests each part of the voice path in order and shows where it breaks: microphone permission, your microphone's level,
          the connection to the voice server, the voice models, speech recognition, the assistant's voice and playback on this device.
          It takes about half a minute; you'll be asked to say two short phrases.
        </p>
        <div className="row wrap">
          <Button variant="primary" big icon={done ? "repeat" : "play"} onClick={() => void start()} disabled={running}>
            {running ? "Checking…" : done ? "Run again" : "Start the check"}
          </Button>
          <Button icon="mic" onClick={async () => setTone((await playTestTone()) ? "A beep just played on this device. Didn't hear it? Check the volume and output device." : "Audio is switched off in this tab: tap the button again.")}>
            Play a test beep
          </Button>
        </div>
        {tone && <p className="muted" role="status">{tone}</p>}

        <ol className="check-steps" aria-label="Steps">
          {steps.map((s, i) => (
            <li key={s.id} className={`check-step ${s.status}`} aria-current={s.status === "running" ? "step" : undefined}>
              <span className="check-icon" aria-hidden="true"><Icon name={ICON[s.status]} size={20} /></span>
              <div className="grow">
                <div className="row">
                  <strong className="grow">{i + 1}. {s.label}</strong>
                  <span className={`badge ${s.status === "pass" ? "ok" : s.status === "fail" ? "danger" : ""}`}>{WORD[s.status]}</span>
                </div>
                {s.prompt && <p className="check-prompt" role="status">{s.prompt}</p>}
                {s.detail && <p className="check-detail">{s.detail}</p>}
                {s.fix && <p className="check-fix"><strong>How to fix: </strong>{s.fix}</p>}
                {s.id === "playback" && asking && (
                  <div className="row wrap">
                    <Button variant="primary" onClick={() => reply(true)}>Yes, I heard it</Button>
                    <Button onClick={() => reply(false)}>No, I heard nothing</Button>
                  </div>
                )}
              </div>
            </li>
          ))}
        </ol>

        {done && (
          <div className={`notice ${fail ? "danger" : "ok"}`}>
            <p ref={live} tabIndex={-1} role="status">
              {fail ? `Step ${steps.indexOf(fail) + 1} failed: ${fail.label.toLowerCase()}. Fix it and run the check again.` : "Everything works: the assistant can hear you and you can hear it."}
            </p>
            <Button icon="file" onClick={() => void navigator.clipboard?.writeText(report(steps))}>Copy results</Button>
          </div>
        )}
        <p className="muted small">On the computer running the app, <code>make audio-check</code> tests the server side from the terminal.</p>
      </main>
    </>
  );
}
