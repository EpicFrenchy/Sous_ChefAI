// @vitest-environment jsdom
import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AudioCheck } from "../pages/audio/AudioCheck";
import { Live } from "../pages/record/Live";
import type { CheckEnv } from "./check";
import { audioRunning, resetAudioForTests, unlockAudio } from "./context";

class FakeAudioContext extends EventTarget {
  static instances: FakeAudioContext[] = [];
  state: AudioContextState = "suspended";
  sampleRate = 48000;
  currentTime = 0;
  destination = {};
  onstatechange: (() => void) | null = null;
  constructor() {
    super();
    FakeAudioContext.instances.push(this);
  }
  createBuffer() {
    return {};
  }
  createBufferSource() {
    return { buffer: null, connect() {}, start() {} };
  }
  async resume() {
    this.state = "running";
    this.onstatechange?.();
  }
}

afterEach(() => {
  vi.unstubAllGlobals();
  resetAudioForTests();
  FakeAudioContext.instances = [];
});

describe("shared audio context", () => {
  it("is created suspended and unlocked by a gesture", async () => {
    vi.stubGlobal("AudioContext", FakeAudioContext);
    expect(audioRunning()).toBe(false);
    expect(await unlockAudio()).toBe(true);
    expect(audioRunning()).toBe(true);
    expect(FakeAudioContext.instances).toHaveLength(1);
  });
});

class FakeWS {
  static OPEN = 1;
  static last: FakeWS;
  readyState = 0;
  onopen: (() => void) | null = null;
  onmessage: ((e: { data: string }) => void) | null = null;
  onclose: (() => void) | null = null;
  constructor(public url: string) {
    FakeWS.last = this;
  }
  send() {}
  close() {}
}

describe("live screen", () => {
  it("asks for a tap when sound is off, and the tap turns it on", async () => {
    vi.stubGlobal("AudioContext", FakeAudioContext);
    vi.stubGlobal("WebSocket", FakeWS);
    // the voice starts on the first snapshot; keep it from touching real audio APIs
    vi.stubGlobal("navigator", { ...navigator, mediaDevices: undefined });
    render(<MemoryRouter initialEntries={["/live/s1"]}><Routes><Route path="/live/:sid" element={<Live makeSocket={(u) => new FakeWS(u) as unknown as WebSocket} />} /></Routes></MemoryRouter>);
    act(() => {
      FakeWS.last.onmessage?.({ data: JSON.stringify({
        type: "snapshot", t: 1, session_id: "s1", simulated: true, capabilities: { scale: true, camera: false, voice: true },
        ended: false, end_reason: "", paused: false, weight: {}, left_to_add: null, engine: { step: 1, steps: 2, step_text: "Melt the butter." },
        mixing: {}, steps: [], timers: [], captions: [], detections: [],
      }) });
    });
    const tap = await screen.findByRole("button", { name: "Tap to turn on sound" });
    expect(screen.getByText(/Sound is off in this tab/)).toBeInTheDocument();
    await userEvent.click(tap);
    expect(screen.queryByText(/Sound is off in this tab/)).not.toBeInTheDocument();
  });
});

describe("audio check page", () => {
  it("runs the steps, asks whether you heard it, and summarizes", async () => {
    const env = (ask: () => Promise<boolean>): CheckEnv => {
      let t = 0;
      return {
        secure: () => true,
        unlockAudio: async () => true,
        audioState: () => "running",
        openMic: async (frame) => {
          const id = setInterval(() => frame(new Int16Array(320), t, -20), 1);
          return { label: "Mic", deviceRate: 48000, stop: () => clearInterval(id) };
        },
        connect(ev) {
          setTimeout(() => ev.welcome(), 0);
          let n = 0;
          return {
            send: () => setTimeout(() => {
              ev.message({ type: "speak", utt_id: 1, sample_rate: 22050 });
              ev.tts({ ref: 1, samples: new Int16Array(10) }, true);
            }, 0),
            sendAudio: () => {
              if (++n === 3) setTimeout(() => ev.message({ type: "transcript", text: "What's next?" }), 0);
            },
            close() {},
          };
        },
        voiceStatus: async () => ({ stt: { ok: true, detail: "STT ok.", fix: "", provider: "w" }, tts: { ok: true, detail: "TTS ok.", fix: "", provider: "p" } }),
        player: (report) => ({ begin() {}, chunk: () => { setTimeout(() => report("started", 1), 0); setTimeout(() => report("ended", 1), 1); } }),
        askHeard: ask,
        now: () => t,
        sleep: async (ms) => { t += ms; await new Promise((r) => setTimeout(r, 1)); },
      };
    };
    render(<MemoryRouter><AudioCheck env={env} /></MemoryRouter>);
    await userEvent.click(screen.getByRole("button", { name: "Start the check" }));
    await userEvent.click(await screen.findByRole("button", { name: "No, I heard nothing" }, { timeout: 4000 }));
    expect(await screen.findByText(/Step 7 failed: playback on this device/)).toBeInTheDocument();
    expect(screen.getByText(/Ring\/Silent switch/)).toBeInTheDocument();
    expect(screen.getByText("Heard: “What's next?”")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Run again" })).toBeEnabled();
  });
});
