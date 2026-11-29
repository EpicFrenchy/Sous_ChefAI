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
    at("/record/setup/a?autopilot=full&speed=20", <RecordRoutes liveSlots={undefined} />);
    expect(await screen.findByText(/Camera access is blocked/)).toBeInTheDocument();
    expect(screen.getByText(/Microphone access is blocked/)).toBeInTheDocument();
    expect(await screen.findByText(/marker 3/)).toBeInTheDocument();
    const go = await screen.findByRole("button", { name: "Continue with reduced capabilities" });
    expect(screen.getByText(/No microphone: use the on-screen buttons/)).toBeInTheDocument();
    vi.stubGlobal("WebSocket", class { static OPEN = 1; readyState = 0; close() {} send() {} });
    await userEvent.click(go);
    expect(bodies[0]).toMatchObject({ recipe_id: "a", mode: "sim", scale: true, camera: true, voice: false, autopilot: "full", speed: 20 });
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
    ended: false, end_reason: "", paused: false, weight: { connected: true, net: 120, target: 200 }, left_to_add: 80,
    engine: { step: 2, steps: 3, step_text: "Add the flour." }, mixing: {},
    steps: [{ order: 1, text: "Melt the butter.", state: "done" }, { order: 2, text: "Add the flour.", state: "current" }, { order: 3, text: "Whisk.", state: "todo" }],
    timers: [{ id: "oven", label: "Oven", remaining_s: 75 }],
    captions: [{ t: 1, who: "assistant", text: "Now 200 grams of flour." }, { t: 2, who: "you", text: "[repeat]" }],
    detections: [{ label: "Flour", tag: 3, simulated: true, presented: true, box: [0.3, 0.2, 0.2, 0.3] }],
  };
}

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
    expect(screen.getByText("Simulated sensors")).toBeInTheDocument();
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

  it("explains a missing scale", () => {
    vi.stubGlobal("WebSocket", FakeWS);
    at("/record/live/s1", <Routes><Route path="live/:sid" element={<Live makeSocket={(u) => new FakeWS(u) as unknown as WebSocket} />} /></Routes>);
    act(() => FakeWS.last!.push({ capabilities: { scale: false, camera: false, voice: false } }));
    expect(screen.getByText(/No scale: confirm amounts by voice/)).toBeInTheDocument();
    expect(screen.getByText("Camera off")).toBeInTheDocument();
  });
});
