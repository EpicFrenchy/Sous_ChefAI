// The "time's up" chime: two soft sine tones on the shared AudioContext (no audio file).
import { audioContext, audioRunning } from "./context";

/** Play the chime. Silent (returns false) until sound has been turned on by a tap. */
export function playChime(): boolean {
  if (typeof AudioContext === "undefined" || !audioRunning()) return false;
  const ctx = audioContext();
  const t0 = ctx.currentTime + 0.02;
  [880, 1320].forEach((freq, i) => {
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.type = "sine";
    osc.frequency.value = freq;
    const start = t0 + i * 0.22;
    gain.gain.setValueAtTime(0, start);
    gain.gain.linearRampToValueAtTime(0.25, start + 0.02);
    gain.gain.exponentialRampToValueAtTime(0.001, start + 0.6);
    osc.connect(gain).connect(ctx.destination);
    osc.start(start);
    osc.stop(start + 0.65);
  });
  return true;
}
