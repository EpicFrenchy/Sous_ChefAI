// @vitest-environment jsdom
import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Snapshot } from "../../live/cookSocket";
import { useMedia } from "../../state/media";
import { card, fakeApi } from "../../test/fakeApi";
import { Live } from "./Live";
import { RecordRoutes } from "./RecordRoutes";

function at(path: string, el = <RecordRoutes />) {
  return render(<MemoryRouter initialEntries={[path]}><Routes><Route path="/record/*" element={el} /><Route path="/review/:sid" element={<h1>Review page</h1>} /></Routes></MemoryRouter>);
}

beforeEach(() => {
  useMedia.setState({ camera: null, mic: null, cameraStatus: "idle", micStatus: "idle" });
});
afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("picker", () => {
  it("sends the chip filters and shows match percentages", async () => {
    const calls = fakeApi({
      "GET /api/recipes": () => ({ items: [card("a", "Apple pie", { match_pct: 60, missing: ["apples", "butter"] }), card("p", "Pancakes", { match_pct: 100, missing: [] })], next_cursor: null }),
    });
    at("/record");
    const items = await screen.findAllByRole("link", { name: /pie|Pancakes/ });
    expect(items[0]).toHaveTextContent("Pancakes"); // best match first
    expect(screen.getByLabelText("You have 60% of the ingredients")).toBeInTheDocument();
    expect(screen.getByText("Missing: apples, butter")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Dessert" }));
    await userEvent.click(screen.getByRole("button", { name: "Can make now" }));
    await vi.waitFor(() => expect(calls.at(-1)).toContain("can_make=now"));
    expect(calls.at(-1)).toContain("category=dessert");
    await userEvent.click(screen.getByRole("button", { name: /Savory/ }));
    await vi.waitFor(() => expect(calls.at(-1)).not.toContain("category="));
  });
});

describe("overview", () => {
  it("shows have and missing, then continues to setup", async () => {
    fakeApi({
      "GET /api/recipes/a": () => ({ card: card("a", "Apple pie"), sources: [], variants: [], recipe: { steps: [1, 2, 3] },
        ingredients: [{ name: "apples", quantity: 900, unit: "g", grams: 900, have: true }, { name: "butter", quantity: 2, unit: "tbsp", grams: 28, have: false }] }),
      "GET /api/setup/check": () => ({ scale: { ok: true, simulated: true, detail: "Simulated scale (no hardware)." }, tags: [], tags_ok: true, tags_detail: "" }),
    });
    at("/record/overview/a");
    expect(await screen.findByRole("heading", { name: "Apple pie" })).toBeInTheDocument();
    expect(screen.getByText("You have 1 of 2")).toBeInTheDocument();
    expect(screen.getByText("Missing", { selector: ".visually-hidden" })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Continue" }));
    expect(await screen.findByRole("heading", { name: "Setup check" })).toBeInTheDocument();
  });
});

describe("overview steps (bugfix 7, problem 5)", () => {
  it("lists every step before cooking, with its type, time and amount", async () => {
    fakeApi({
      "GET /api/recipes/a": () => ({ card: card("a", "Apple pie"), sources: [], variants: [], ingredients: [],
        recipe: {
          ingredients: [{ id: "apples", name: "apples", grams: 900 }],
          steps: [
            { id: "s1", order: 1, instruction_text: "Preheat the oven.", action_type: "heat" },
            { id: "s2", order: 2, instruction_text: "Add the apples.", action_type: "add", ingredient_refs: ["apples"] },
            { id: "s3", order: 3, instruction_text: "Bake 40 to 50 minutes.", action_type: "cook", completion: { kind: "timer_elapsed", seconds: 2400, max_seconds: 3000 } },
            { id: "s4", order: 4, instruction_text: "Serve.", action_type: "finish" },
          ] } }),
    });
    at("/record/overview/a");
    expect(await screen.findByRole("heading", { name: "Apple pie" })).toBeInTheDocument();
    const list = screen.getByRole("list", { name: "Steps" });
    const items = within(list).getAllByRole("listitem");
    expect(items).toHaveLength(4);
    expect(items[0]).toHaveTextContent("Preheat the oven.");
    expect(items[0]).toHaveTextContent("Cook"); // an older "heat" step reads as cook
    expect(items[1]).toHaveTextContent("900 g");
    expect(items[2]).toHaveTextContent("40 to 50 min");
    expect(items[3]).toHaveTextContent("Serve.");
    expect(items[3]).toHaveTextContent("Finish");
  });
});

describe("setup", () => {
  it("explains missing devices and starts with reduced capabilities", async () => {
    vi.stubGlobal("navigator", { ...navigator, mediaDevices: { getUserMedia: () => Promise.reject(Object.assign(new Error("x"), { name: "NotAllowedError" })) } });
    const bodies: unknown[] = [];
    fakeApi({
      "GET /api/setup/check": () => ({ scale: { ok: true, simulated: true, detail: "Simulated scale (no hardware)." }, tags: [{ ingredient: "flour", marker_id: 3, mapped: true }], tags_ok: true, tags_detail: "" }),
      "POST /api/sessions": async (_u, req) => {
        bodies.push(await req.json());
        return new Response(JSON.stringify({ id: "s1" }), { status: 201, headers: { "content-type": "application/json" } });
      },
    });
    at("/record/setup/a?vision=simulated&autopilot=full&speed=20", <RecordRoutes liveSlots={undefined} />);
    expect(await screen.findByText(/Camera access is blocked/)).toBeInTheDocument();
    expect(screen.getByText(/Microphone access is blocked/)).toBeInTheDocument();
    expect(await screen.findByText(/marker 3/)).toBeInTheDocument();
    const go = await screen.findByRole("button", { name: "Continue with reduced capabilities" });
    expect(screen.getByText(/No microphone: use the on-screen buttons/)).toBeInTheDocument();
    vi.stubGlobal("WebSocket", class { static OPEN = 1; readyState = 0; close() {} send() {} });
    await userEvent.click(go);
    expect(bodies[0]).toMatchObject({ recipe_id: "a", vision: "simulated", scale: true, camera: true, voice: false, autopilot: "full", speed: 20 });
  });
});

class FakeWS {
  static OPEN = 1;
  static last: FakeWS | null = null;
  readyState = 0;
  sent: string[] = [];
  onopen: (() => void) | null = null;
  onmessage: ((e: { data: string }) => void) | null = null;
  onclose: (() => void) | null = null;
  constructor(public url: string) {
    FakeWS.last = this;
  }
  send(d: string) {
    this.sent.push(d);
  }
  close() {}
  open() {
    this.readyState = 1;
    this.onopen?.();
  }
  push(s: Partial<Snapshot>) {
    this.onmessage?.({ data: JSON.stringify({ ...base(), ...s }) });
  }
}

function base(): Snapshot {
  return {
    type: "snapshot", t: 3, session_id: "s1", simulated: true, capabilities: { scale: true, camera: true, voice: false },
    vision_mode: "simulated", camera_simulated: true, scale_simulated: true, expected: null,
    detection: { state: "idle", candidate: null, wrong: null, unregistered: [] },
    camera: { receiving: true, fps: null, frame_size: null, quality: null }, manual_allowed: false,
    ended: false, end_reason: "", paused: false, weight: { connected: true, net: 120, target: 200 }, left_to_add: 80,
    engine: { step: 2, steps: 3, step_text: "Add the flour." }, mixing: {},
    steps: [{ order: 1, text: "Melt the butter.", state: "done" }, { order: 2, text: "Add the flour.", state: "current" }, { order: 3, text: "Whisk.", state: "todo" }],
    timers: [{ id: "oven", label: "Oven", remaining_s: 75 }],
    captions: [{ t: 1, who: "assistant", text: "Now 200 grams of flour." }, { t: 2, who: "you", text: "[repeat]" }],
    detections: [{ label: "Flour", tag: 3, simulated: true, presented: true, box: [0.3, 0.2, 0.2, 0.3] }],
  };
}

describe("setup defaults", () => {
  it("starts a real-camera session by default", async () => {
    vi.stubGlobal("navigator", { ...navigator, mediaDevices: { getUserMedia: () => Promise.reject(Object.assign(new Error("x"), { name: "NotFoundError" })) } });
    const bodies: unknown[] = [];
    fakeApi({
      "GET /api/setup/check": () => ({ scale: { ok: true, simulated: true, detail: "No USB scale found, so a SIMULATED scale is used." }, tags: [], tags_ok: true, tags_detail: "" }),
      "POST /api/sessions": async (_u, req) => {
        bodies.push(await req.json());
        return new Response(JSON.stringify({ id: "s1" }), { status: 201, headers: { "content-type": "application/json" } });
      },
    });
    at("/record/setup/a");
    expect(await screen.findByRole("radio", { name: "Real camera" })).toBeChecked();
    expect(screen.getByText(/Nothing is confirmed without a tag in view/)).toBeInTheDocument();
    expect(await screen.findByText(/SIMULATED scale is used/)).toBeInTheDocument();
    vi.stubGlobal("WebSocket", class { static OPEN = 1; readyState = 0; close() {} send() {} });
    await userEvent.click(await screen.findByRole("button", { name: /Continue with reduced capabilities|Start cooking/ }));
    expect(bodies[0]).toMatchObject({ vision: "real", scale_source: "auto", autopilot: "off", camera: false });
  });
});

describe("vision panel", () => {
  function live() {
    vi.stubGlobal("WebSocket", FakeWS);
    fakeApi({ "POST /api/sessions/s1/confirm-ingredient": () => new Response(null, { status: 204 }) });
    at("/record/live/s1", <Routes><Route path="live/:sid" element={<Live makeSocket={(u) => new FakeWS(u) as unknown as WebSocket} />} /></Routes>);
    return FakeWS.last!;
  }
  const realSnap = (extra: Partial<Snapshot>): Partial<Snapshot> => ({
    simulated: false, vision_mode: "real", camera_simulated: false, scale_simulated: false, detections: [],
    engine: { step: 1, steps: 3, step_text: "Add the flour.", weight_phase: "await_container" },
    expected: { ingredient: "flour", marker_id: 1 },
    detection: { state: "looking", candidate: null, wrong: null, unregistered: [] },
    camera: { receiving: true, fps: 10, frame_size: [640, 480], quality: null }, manual_allowed: false,
    ...extra,
  });

  it("says what it is looking for and never claims a detection without evidence", () => {
    const ws = live();
    act(() => ws.push(realSnap({})));
    expect(screen.getByRole("heading", { name: "Looking for: flour" })).toBeInTheDocument();
    expect(screen.getByText("Show the flour container to the camera.")).toBeInTheDocument();
    expect(screen.queryByText(/detected ✓/)).not.toBeInTheDocument();
    expect(screen.queryByText(/SIMULATED/)).not.toBeInTheDocument();
    expect(screen.queryByText("Pour onto the scale")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /manually/ })).not.toBeInTheDocument();
  });

  it("shows progress, a wrong container, glare, and unassigned tags", () => {
    const ws = live();
    act(() => ws.push(realSnap({ detection: { state: "candidate", candidate: { marker_id: 1, ingredient: "flour", frames: 4, needed: 8 }, wrong: null, unregistered: [33] },
      camera: { receiving: true, fps: 10, frame_size: [640, 480], quality: { brightness: 180, glare_fraction: 0.05, glare: true, dark: false } } })));
    expect(screen.getByRole("progressbar", { name: "Recognizing the flour tag" })).toHaveAttribute("aria-valuenow", "4");
    expect(screen.getByText(/Tag #33 isn't assigned/)).toBeInTheDocument();
    expect(screen.getByText(/Glare on the picture/)).toBeInTheDocument();
    act(() => ws.push(realSnap({ detection: { state: "wrong", candidate: null, wrong: { marker_id: 2, ingredient: "sugar" }, unregistered: [] } })));
    expect(screen.getByText("That's the sugar. This step needs the flour.")).toBeInTheDocument();
  });

  it("camera not receiving: waits, then offers manual confirmation", async () => {
    const ws = live();
    act(() => ws.push(realSnap({ camera: { receiving: false, fps: 0, frame_size: null, quality: null } })));
    expect(screen.getByText(/Camera not receiving video/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /manually/ })).not.toBeInTheDocument();
    act(() => ws.push(realSnap({ camera: { receiving: false, fps: 0, frame_size: null, quality: null }, manual_allowed: true })));
    const calls = (globalThis.fetch as unknown as { mock: { calls: unknown[][] } }).mock.calls;
    await userEvent.click(screen.getByRole("button", { name: "Confirm flour manually" }));
    await vi.waitFor(() => expect(calls.some((c) => String((c[0] as Request).url).endsWith("/api/sessions/s1/confirm-ingredient"))).toBe(true));
  });

  it("outlines real tags and says detected only after confirmation", () => {
    const ws = live();
    act(() => ws.push(realSnap({ detections: [{ label: "flour", tag: 1, presented: true, corners: [[10, 10], [110, 10], [110, 110], [10, 110]] }] })));
    expect(document.querySelector(".tag-overlay polygon")).not.toBeNull();
    expect(screen.getByText("#1 flour")).toBeInTheDocument();
    act(() => ws.push(realSnap({ engine: { step: 1, steps: 3, step_text: "Add the flour.", weight_phase: "pouring" }, detection: { state: "confirmed", candidate: null, wrong: null, unregistered: [] } })));
    expect(screen.getByText(/Flour detected ✓/)).toBeInTheDocument();
    expect(screen.getByText("Pour onto the scale")).toBeInTheDocument();
  });
});

describe("live cooking", () => {
  it("renders the snapshot and sends button and keyboard commands", async () => {
    vi.stubGlobal("WebSocket", FakeWS);
    const ended = vi.fn(() => ({}));
    fakeApi({ "POST /api/sessions/s1/end": ended });
    at("/record/live/s1", <Routes><Route path="live/:sid" element={<Live makeSocket={(u) => new FakeWS(u) as unknown as WebSocket} />} /></Routes>);
    const ws = FakeWS.last!;
    expect(ws.url).toMatch(/\/ws\/cook\/s1$/);
    act(() => {
      ws.open();
      ws.push({});
    });
    expect(screen.getByText("Step 2 of 3")).toBeInTheDocument();
    expect(screen.getAllByText("Add the flour.").length).toBeGreaterThan(0);
    expect(screen.getByText("80 g")).toBeInTheDocument();
    expect(screen.getByRole("progressbar", { name: "Amount added" })).toHaveAttribute("aria-valuenow", "60");
    expect(screen.getByText("Flour ✓")).toBeInTheDocument();
    expect(screen.getByText("SIMULATED camera")).toBeInTheDocument();
    expect(screen.getByText(/SIMULATED camera and scale: containers are shown by the simulator/)).toBeInTheDocument();
    expect(within(screen.getByRole("list", { name: "Timers" })).getByText("1:15")).toBeInTheDocument();
    expect(screen.getByText("Now 200 grams of flour.")).toBeInTheDocument();
    expect(screen.getByRole("listitem", { current: "step" })).toHaveTextContent("Add the flour.");

    await userEvent.click(screen.getByRole("button", { name: "Next" }));
    await userEvent.click(screen.getByRole("button", { name: "Repeat" }));
    await userEvent.click(screen.getByRole("button", { name: "Pause" }));
    await userEvent.keyboard("n");
    expect(ws.sent.map((s) => JSON.parse(s).text)).toEqual(["next", "repeat", "pause", "next"]);

    act(() => ws.push({ paused: true }));
    expect(screen.getByRole("button", { name: "Resume" })).toBeInTheDocument();
    expect(screen.getByText(/Paused/)).toBeInTheDocument();

    act(() => ws.push({ ended: true, end_reason: "completed", timers: [] }));
    expect(screen.getByRole("button", { name: "Next" })).toBeDisabled();
    await userEvent.click(screen.getByRole("button", { name: "Review the session" }));
    expect(await screen.findByRole("heading", { name: "Review page" })).toBeInTheDocument();
    expect(ended).toHaveBeenCalled();
  });

  it("controls the step's timer with Start, Pause and Resume, and chimes at time's up", async () => {
    vi.stubGlobal("WebSocket", FakeWS);
    const chime = vi.spyOn(await import("../../audio/chime"), "playChime").mockReturnValue(true);
    at("/record/live/s1", <Routes><Route path="live/:sid" element={<Live makeSocket={(u) => new FakeWS(u) as unknown as WebSocket} />} /></Routes>);
    const ws = FakeWS.last!;
    const timer = { label: "Beating", seconds: 180 };
    const stepTimer = { id: "step:beat", label: "Beating", step: true };
    act(() => {
      ws.open();
      ws.push({ step_timer: { ...timer, phase: "ready", remaining_s: null }, timers: [], chimes: 0 });
    });
    const panel = () => screen.getByRole("region", { name: "Beating" });
    expect(within(panel()).getByText("Not started")).toBeInTheDocument();
    expect(within(panel()).getByText("3:00")).toBeInTheDocument();
    await userEvent.click(within(panel()).getByRole("button", { name: "Start" }));
    act(() => ws.push({ step_timer: { ...timer, phase: "running", remaining_s: 120 }, timers: [{ ...stepTimer, remaining_s: 120 }], chimes: 0 }));
    expect(within(panel()).getByText("2:00")).toBeInTheDocument();
    expect(screen.queryByRole("list", { name: "Timers" })).toBeNull(); // shown in the panel only
    await userEvent.click(within(panel()).getByRole("button", { name: "Pause" }));
    act(() => ws.push({ step_timer: { ...timer, phase: "paused", remaining_s: 102 }, timers: [{ ...stepTimer, remaining_s: 102, paused: true }], chimes: 0 }));
    expect(within(panel()).getByText("Paused")).toBeInTheDocument();
    expect(within(panel()).getByText("1:42")).toBeInTheDocument();
    await userEvent.click(within(panel()).getByRole("button", { name: "Resume" }));
    expect(ws.sent.map((x) => JSON.parse(x).text)).toEqual(["start", "wait", "resume"]);
    expect(chime).not.toHaveBeenCalled();
    act(() => ws.push({ step_timer: null, timers: [], chimes: 1 }));
    expect(chime).toHaveBeenCalledTimes(1);
    chime.mockRestore();
  });

  it("shows a range and labels simulated time on the banner", () => {
    vi.stubGlobal("WebSocket", FakeWS);
    at("/record/live/s1", <Routes><Route path="live/:sid" element={<Live makeSocket={(u) => new FakeWS(u) as unknown as WebSocket} />} /></Routes>);
    const timer = { label: "Baking", seconds: 540, range: "9 to 11 minutes", checked: false };
    act(() => FakeWS.last!.push({ step_timer: { ...timer, phase: "running", remaining_s: 300 }, timers: [], chimes: 0,
      camera_simulated: true, time_scale: { speed: 1, fast_timers: true, real_time: false } }));
    expect(screen.getByText("9 to 11 minutes")).toBeInTheDocument();
    expect(screen.getByText(/Timers are not real time: waiting is fast-forwarded/)).toBeInTheDocument();
  });

  it("does not mention time on the banner when timers are real time", () => {
    vi.stubGlobal("WebSocket", FakeWS);
    at("/record/live/s1", <Routes><Route path="live/:sid" element={<Live makeSocket={(u) => new FakeWS(u) as unknown as WebSocket} />} /></Routes>);
    act(() => FakeWS.last!.push({ camera_simulated: true, time_scale: { speed: 1, fast_timers: false, real_time: true } }));
    expect(screen.queryByText(/Timers are not real time/)).toBeNull();
  });

  it("shows the bake with the oven timer, re-syncs after a hidden tab and says the bake ended", async () => {
    vi.stubGlobal("WebSocket", FakeWS);
    at("/record/live/s1", <Routes><Route path="live/:sid" element={<Live makeSocket={(u) => new FakeWS(u) as unknown as WebSocket} />} /></Routes>);
    const ws = FakeWS.last!;
    const bake = { label: "Baking", seconds: 540, background: true };
    const oven = { id: "oven", label: "Oven preheat", remaining_s: 75, state: "running" as const };
    const line = { id: "step:bake", label: "Baking", step: true, background: true };
    act(() => {
      ws.open();
      ws.push({ step_timer: { ...bake, phase: "ready", remaining_s: 540 }, timers: [oven, { ...line, remaining_s: 540, state: "not_started" }], chimes: 0 });
    });
    const strip = () => screen.getByRole("list", { name: "Timers" });
    expect(within(strip()).getByText("Oven preheat")).toBeInTheDocument();
    expect(within(strip()).getByText("Baking")).toBeInTheDocument();
    expect(within(strip()).getByText("Not started")).toBeInTheDocument();
    // The bake card has only the controls; the time is in the strip.
    const card = screen.getByRole("region", { name: "Baking" });
    expect(within(card).queryByText("9:00")).toBeNull();
    expect(within(card).getByRole("button", { name: "Start" })).toBeInTheDocument();
    act(() => ws.push({ step_timer: { ...bake, phase: "running", remaining_s: 400 }, timers: [oven, { ...line, remaining_s: 400, state: "running" }], chimes: 0 }));
    expect(within(strip()).getByText("6:40")).toBeInTheDocument();

    // The tab is hidden; the bake ends meanwhile; back on the tab the page re-syncs and says so.
    const vis = vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
    act(() => { document.dispatchEvent(new Event("visibilitychange")); });
    act(() => ws.push({ step_timer: { ...bake, phase: "done", remaining_s: 0 }, timers: [oven], chimes: 1 }));
    vis.mockReturnValue("visible");
    act(() => { document.dispatchEvent(new Event("visibilitychange")); });
    expect(ws.sent.map((x) => JSON.parse(x).type)).toContain("sync");
    expect(screen.getByRole("alert")).toHaveTextContent("Bake time is up. Take the tray out");
    await userEvent.click(within(screen.getByRole("alert")).getByRole("button", { name: "OK" }));
    expect(screen.queryByText(/Bake time is up/)).toBeNull();
    vis.mockRestore();
  });

  it("explains a missing scale", () => {
    vi.stubGlobal("WebSocket", FakeWS);
    at("/record/live/s1", <Routes><Route path="live/:sid" element={<Live makeSocket={(u) => new FakeWS(u) as unknown as WebSocket} />} /></Routes>);
    act(() => FakeWS.last!.push({ capabilities: { scale: false, camera: false, voice: false } }));
    expect(screen.getByText(/No scale: confirm amounts by voice/)).toBeInTheDocument();
    expect(screen.getByText("Camera off")).toBeInTheDocument();
  });
});

describe("recipe read-out (bugfix 7 M6)", () => {
  const detail = () => ({ card: card("a", "Apple pie"), sources: [], variants: [],
    ingredients: [{ name: "apples", quantity: 900, unit: "g", grams: 900, have: true }],
    recipe: { ingredients: [{ id: "apples", name: "apples", grams: 900 }],
      steps: [{ id: "s1", order: 1, instruction_text: "Preheat the oven.", action_type: "setup" }, { id: "s2", order: 2, instruction_text: "Serve.", action_type: "finish" }] } });

  it("previews every step and the read-out, then asks for it at setup", async () => {
    fakeApi({
      "GET /api/recipes/a": detail,
      "GET /api/recipes/a/readout": () => ({ text: "Here is the plan for Apple pie: 2 steps. First, preheat the oven. Finally, serve. Say start when you are ready, or say read it again.", estimated_s: 9.6 }),
      "GET /api/setup/check": () => ({ scale: { ok: true, simulated: true, detail: "" }, tags: [], tags_ok: true, tags_detail: "" }),
    });
    at("/record/overview/a");
    await userEvent.click(await screen.findByRole("button", { name: "Preview recipe" }));
    expect(await screen.findByRole("heading", { name: "Preview: Apple pie" })).toBeInTheDocument();
    expect(within(screen.getByRole("list", { name: "Preview steps" })).getAllByRole("listitem")).toHaveLength(2);
    expect(await screen.findByText(/First, preheat the oven\. Finally, serve\./)).toBeInTheDocument();
    expect(screen.getByText(/About 10 seconds/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Read me the recipe" }));
    expect(await screen.findByRole("heading", { name: "Setup check" })).toBeInTheDocument();
  });

  it("shows the plan in large type with Skip and Read me the recipe, then yes / no when asked", async () => {
    vi.stubGlobal("WebSocket", FakeWS);
    at("/record/live/s1", <Routes><Route path="live/:sid" element={<Live makeSocket={(u) => new FakeWS(u) as unknown as WebSocket} />} /></Routes>);
    const ws = FakeWS.last!;
    act(() => {
      ws.open();
      ws.push({ briefing: { text: "Here is the plan for Pancakes: 16 steps.", asked: false } });
    });
    expect(screen.getByText("The plan")).toBeInTheDocument();
    expect(screen.getByText("Here is the plan for Pancakes: 16 steps.")).toHaveClass("briefing-text");
    expect(screen.queryByText(/^Step \d+ of/)).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Read me the recipe" }));
    await userEvent.click(screen.getByRole("button", { name: "Skip, start cooking" }));
    act(() => ws.push({ briefing: { text: null, asked: true } }));
    await userEvent.click(screen.getByRole("button", { name: "Yes, read it" }));
    await userEvent.click(screen.getByRole("button", { name: "No, start cooking" }));
    expect(ws.sent.map((s) => JSON.parse(s).text)).toEqual(["read it again", "skip", "yes", "no"]);
    act(() => ws.push({ briefing: null }));
    expect(screen.getByText("Step 2 of 3")).toBeInTheDocument();
  });
});
