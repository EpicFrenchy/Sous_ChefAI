// One AudioContext for the whole app (microphone capture, the assistant's voice, meters).
//
// Browsers start an AudioContext *suspended* unless it is created or resumed during a user
// gesture (tap, click, key). Safari on iPhone/iPad is strict about it, and every browser is
// after a reload. A suspended context is silent in both directions: the mic worklet gets no
// samples and scheduled speech never plays. So we create and resume the context on the user's
// first gesture anywhere in the app, and screens that need sound check `audioRunning()` and
// show a "Tap to turn on sound" button when it isn't.

let ctx: AudioContext | null = null;
const listeners = new Set<(running: boolean) => void>();

function notify(): void {
  const running = audioRunning();
  listeners.forEach((f) => f(running));
}

/** The shared context (created suspended if there was no gesture yet). */
export function audioContext(): AudioContext {
  if (!ctx || ctx.state === "closed") {
    ctx = new AudioContext();
    ctx.onstatechange = notify;
  }
  return ctx;
}

export function audioRunning(): boolean {
  return !!ctx && ctx.state === "running";
}

export function audioState(): AudioContextState | "none" {
  return ctx ? ctx.state : "none";
}

/** Call from inside a gesture handler: creates/resumes the context and plays one silent sample
 * (iOS only fully unlocks output after something has played). */
export function unlockAudio(): Promise<boolean> {
  if (typeof AudioContext === "undefined") return Promise.resolve(false);
  const c = audioContext();
  try {
    const b = c.createBuffer(1, 1, c.sampleRate);
    const s = c.createBufferSource();
    s.buffer = b;
    s.connect(c.destination);
    s.start(0);
  } catch {
    /* ignore */
  }
  return c
    .resume()
    .then(() => {
      notify();
      return c.state === "running";
    })
    .catch(() => false);
}

/** Unlock on the first gesture anywhere (kept until the context is running). */
export function installAudioUnlock(): () => void {
  const on = () => {
    void unlockAudio().then((ok) => {
      if (ok) remove();
    });
  };
  const events = ["pointerdown", "keydown", "touchend"] as const;
  const remove = () => events.forEach((e) => window.removeEventListener(e, on, true));
  events.forEach((e) => window.addEventListener(e, on, true));
  return remove;
}

/** Subscribe to running/suspended changes. */
export function onAudioState(f: (running: boolean) => void): () => void {
  listeners.add(f);
  return () => listeners.delete(f);
}

/** For tests. */
export function resetAudioForTests(): void {
  ctx = null;
  listeners.clear();
}
