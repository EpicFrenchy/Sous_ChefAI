// @vitest-environment jsdom
import { render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { fakeApi } from "../../test/fakeApi";
import { clock, DebugTimers } from "./DebugTimers";

afterEach(() => vi.restoreAllMocks());

describe("debug timers", () => {
  it("formats m:ss", () => {
    expect(clock(600)).toBe("10:00");
    expect(clock(59.9)).toBe("0:59");
    expect(clock(-3)).toBe("0:00");
  });

  it("lists every timer with its step, duration, running time, remaining and state", async () => {
    fakeApi({
      "GET /api/debug/timers": () => [{
        session_id: "abcdef123456", recipe: "Cookies", step_id: "bake", status: "running", now: 100, clock: "real",
        time_scale: { speed: 1, fast_timers: false }, ended: false,
        timers: [
          { id: "step:bake", label: "Baking", kind: "step", step_id: "bake", duration_s: 540, running_s: 60, remaining_s: 480, state: "running" },
          { id: "oven_preheat", label: "Oven preheat", kind: "recipe", step_id: null, duration_s: 600, running_s: 600, remaining_s: 0, state: "finished" },
        ],
      }],
    });
    render(<MemoryRouter><DebugTimers intervalMs={60_000} /></MemoryRouter>);
    const section = await screen.findByRole("region", { name: "Session Cookies" });
    const rows = within(section).getAllByRole("row");
    expect(rows[1]).toHaveTextContent("step:bake");
    expect(rows[1]).toHaveTextContent("9:00");
    expect(rows[1]).toHaveTextContent("1:00");
    expect(rows[1]).toHaveTextContent("8:00");
    expect(rows[1]).toHaveTextContent("running");
    expect(rows[2]).toHaveTextContent("finished");
  });
});
