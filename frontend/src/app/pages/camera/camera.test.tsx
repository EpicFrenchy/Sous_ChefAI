// @vitest-environment jsdom
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it } from "vitest";
import type { CameraDetections } from "../../../camera/protocol";
import { fakeApi } from "../../test/fakeApi";
import { Containers } from "../settings/Containers";
import { describe as describeFrame } from "./CameraTest";

const base: CameraDetections = {
  type: "detections", seq: 1, frame_size: [640, 480], markers: [], fps: 7.8,
  quality: { brightness: 120, glare_fraction: 0, glare: false, dark: false },
};

describe("camera test", () => {
  it("says nothing detected for an empty picture, and waits without video", () => {
    expect(describeFrame(null, true).status).toBe("Waiting for video…");
    expect(describeFrame(base, true).status).toBe("Waiting for video…"); // stale: never an old result
    expect(describeFrame(base, false)).toEqual({ status: "Nothing detected", warnings: [] });
  });

  it("names tags and flags unregistered ones, with glare and dark warnings", () => {
    const d: CameraDetections = {
      ...base,
      markers: [
        { id: 1, corners: [[0, 0], [10, 0], [10, 10], [0, 10]], ingredient: "all-purpose flour", label: "FLOUR" },
        { id: 33, corners: [[0, 0], [10, 0], [10, 10], [0, 10]], ingredient: null, label: null },
      ],
      quality: { brightness: 30, glare_fraction: 0.05, glare: true, dark: true },
    };
    const r = describeFrame(d, false);
    expect(r.status).toBe("Detected: #1 all-purpose flour, #33 (not registered)");
    expect(r.warnings).toHaveLength(2);
    expect(r.warnings[0]).toMatch(/^Glare/);
  });
});

describe("containers page", () => {
  it("lists what the camera reads: your tags over the built-in ones", async () => {
    fakeApi({
      "GET /api/me/container-tags": () => [{ id: "t1", marker_id: 1, ingredient: "rye flour", label: "", tare_g: null }],
      "GET /api/me/container-tags/effective": () => [
        { marker_id: 1, ingredient: "rye flour", label: "rye flour", source: "yours" },
        { marker_id: 2, ingredient: "sugar", label: "SUGAR", source: "built-in" },
      ],
    });
    render(<MemoryRouter><Containers /></MemoryRouter>);
    const list = await screen.findByRole("list", { name: "Tags the camera reads" });
    expect(list).toHaveTextContent("#1rye flourYours");
    expect(list).toHaveTextContent("#2sugarBuilt-in");
    expect(screen.getByText(/at least 4 cm per side/, { selector: "li" })).toBeInTheDocument();
    expect(screen.getAllByRole("link", { name: /Test the camera/ })[0]).toHaveAttribute("href", "/camera-test");
  });
});
