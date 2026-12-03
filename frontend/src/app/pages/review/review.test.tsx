// @vitest-environment jsdom
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import * as library from "../../media/library";
import * as recorderStore from "../../state/recorder";
import { useRecorder } from "../../state/recorder";
import { fakeApi } from "../../test/fakeApi";
import { Review, sidecar } from "./Review";

const session = { id: "s1", recipe_id: "p", recipe_title: "Pancakes", mode: "sim", status: "ended", started_at: "2026-11-01T10:00:00Z",
  ended_at: "2026-11-01T10:20:00Z", capabilities: {}, has_notes: false };
const markers = [{ t: 0, kind: "step", label: "Step 1: Melt the butter." }, { t: 40, kind: "wrong_container", label: "That's the sugar." }, { t: 60, kind: "timer", label: "Rest timer started" }];
const metrics = { total_s: 1200, steps_completed: 16, steps_total: 16, mixing_s: 45, wrong_container: 1, overshoots: 0, repeats: 2, skips: 0, pauses: 1,
  steps: [
    { order: 1, text: "Melt the butter.", actual_s: 90, expected_s: 30, over_by_s: 45, status: "completed", visits: 1, timer_s: null },
    { order: 2, text: "Rest the batter.", actual_s: 400, expected_s: 300, over_by_s: 0, status: "completed", visits: 2, timer_s: 300 },
    { order: 3, text: "Flip.", actual_s: 2, expected_s: 30, over_by_s: 0, status: "skipped", visits: 1, timer_s: null },
    { order: 4, text: "Serve.", actual_s: 0, expected_s: 30, over_by_s: 0, status: "not_reached", visits: 0, timer_s: null },
  ] };

afterEach(() => {
  vi.restoreAllMocks();
  useRecorder.setState({ status: "idle", sessionId: null, message: "" });
});

function show(path: string) {
  render(<MemoryRouter initialEntries={[path]}><Routes><Route path="/review/:sessionId" element={<Review />} /><Route path="/" element={<h1>Home page</h1>} /></Routes></MemoryRouter>);
}

describe("review", () => {
  it("asks for notes, shows timeline, metrics and narrative, and saves a pending video", async () => {
    let notesAsked = false;
    const posted: unknown[] = [];
    fakeApi({
      "GET /api/sessions/s1": () => session,
      "GET /api/sessions/s1/timeline": () => ({ recipe: "Pancakes", markers }),
      "GET /api/sessions/s1/notes": () => notesAsked
        ? { status: "ready", metrics, narrative: { summary: "You finished in 20 minutes.", tips: [{ text: "Check labels before pouring.", metric_keys: ["wrong_container"] }], source: "template" } }
        : new Response(JSON.stringify({ detail: "No notes yet." }), { status: 404, headers: { "content-type": "application/json" } }),
      "POST /api/sessions/s1/notes": () => {
        notesAsked = true;
        return new Response(JSON.stringify({ status: "pending", metrics: {}, narrative: {} }), { status: 202, headers: { "content-type": "application/json" } });
      },
      "POST /api/me/recordings": async (_u, req) => {
        posted.push(await req.json());
        return new Response(JSON.stringify({ id: "r9", name: "x", session_id: "s1", duration_s: 3, size_bytes: 5, mime: "video/webm", created_at: "2026-11-01T10:30:00Z", storage: "local" }), { status: 201, headers: { "content-type": "application/json" } });
      },
    });
    const video = new Blob(["12345"], { type: "video/webm" });
    vi.spyOn(recorderStore, "pendingVideo").mockResolvedValue({ blob: video, meta: { id: "s1", sessionId: "s1", recipe: "Pancakes", mime: "video/webm", startedAt: 0, durationS: 3, sync: [{ video_s: 0, session_t: 0 }, { video_s: 30, session_t: 60 }], state: "finished", chunkKind: "memory" } });
    vi.spyOn(library, "getVideo").mockResolvedValue(video);
    vi.spyOn(library, "getThumbnail").mockResolvedValue(undefined);
    vi.spyOn(library, "saveLocal").mockResolvedValue();
    vi.spyOn(library, "deleteLocal").mockResolvedValue();
    globalThis.URL.createObjectURL = () => "blob:x";
    globalThis.URL.revokeObjectURL = () => {};

    show("/review/s1");
    expect(await screen.findByRole("heading", { name: "Pancakes" })).toBeInTheDocument();
    expect(await screen.findByText("You finished in 20 minutes.", {}, { timeout: 4000 })).toBeInTheDocument();
    expect(screen.getByText("Check labels before pouring.")).toBeInTheDocument();
    expect(screen.getByText("Wrong container", { selector: "dt" }).nextSibling).toHaveTextContent("1");
    expect(screen.getByText("slower", { exact: false })).toBeInTheDocument();
    // One row per step: measured time, how long the timer really ran, skipped / not reached.
    const rest = screen.getByText(/Rest the batter/).closest("tr")!;
    expect(rest).toHaveTextContent("2 visits");
    expect(rest).toHaveTextContent("6:40");
    expect(rest).toHaveTextContent("5:00");
    expect(screen.getByText(/Flip\./).closest("tr")).toHaveTextContent("Skipped");
    expect(screen.getByText(/Serve\./).closest("tr")).toHaveTextContent("Not reached");
    expect(screen.getByText("That's the sugar.")).toBeInTheDocument();
    expect(screen.getAllByText("Wrong container").length).toBeGreaterThan(1);
    expect(screen.getByRole("button", { name: /Download timeline/ })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Session log" })).toHaveAttribute("href", "/api/sessions/s1/log");

    const name = await screen.findByLabelText("Name");
    expect((name as HTMLInputElement).value).toContain("Pancakes");
    await userEvent.clear(name);
    await userEvent.type(name, "Sunday pancakes");
    await userEvent.click(screen.getByRole("button", { name: "Save recording" }));
    await vi.waitFor(() => expect(posted).toHaveLength(1));
    expect(posted[0]).toMatchObject({ name: "Sunday pancakes", session_id: "s1", size_bytes: 5, mime: "video/webm" });
  });

  it("builds a sidecar with video times for each marker", () => {
    const out = sidecar(session as never, markers, [{ video_s: 0, session_t: 0 }, { video_s: 30, session_t: 60 }], null);
    expect(out.markers.map((m) => m.video_s)).toEqual([0, 20, 30]);
    expect(out.format).toBe("sous-chef-session-timeline/1");
  });
});
