// @vitest-environment jsdom
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useAuth } from "../../state/auth";
import { DEFAULT_SETTINGS, useSettings } from "../../state/settings";
import { fakeApi } from "../../test/fakeApi";
import { CalibrationWizard, DataSection, PantrySection, RecordingSection, TagsSection, VoiceSection } from "./sections";
import { Profile } from "./Settings";

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });

beforeEach(() => useSettings.setState({ settings: { ...DEFAULT_SETTINGS }, loaded: true }));
afterEach(() => vi.restoreAllMocks());

describe("settings", () => {
  it("saves voice preferences", async () => {
    const puts: unknown[] = [];
    fakeApi({
      "GET /api/me/voices": () => [{ id: "en_US-joe-medium", label: "Joe (US English)" }],
      "PUT /api/me/settings": async (_u, r) => {
        const b = await r.json();
        puts.push(b);
        return b;
      },
    });
    render(<VoiceSection />);
    expect(await screen.findByRole("option", { name: "Joe (US English)" })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("radio", { name: "Brief" }));
    expect(puts.at(-1)).toMatchObject({ verbosity: "terse" });
    expect(useSettings.getState().settings.verbosity).toBe("terse");
    // Bugfix 7 M6: read the recipe before cooking, On by default.
    expect(screen.getByRole("radio", { name: "On" })).toBeChecked();
    await userEvent.click(screen.getByRole("radio", { name: "Ask" }));
    expect(puts.at(-1)).toMatchObject({ readout: "ask" });
  });

  it("explains recording privacy and switches to cloud copies", async () => {
    const puts: unknown[] = [];
    fakeApi({ "PUT /api/me/settings": async (_u, r) => { const b = await r.json(); puts.push(b); return b; } });
    render(<RecordingSection />);
    expect(screen.getByText(/videos are stored in this browser and never leave it/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("radio", { name: "This device and a cloud copy" }));
    expect(puts.at(-1)).toMatchObject({ recording_storage: "cloud" });
    await userEvent.click(screen.getByRole("checkbox", { name: /Record video/ }));
    expect(puts.at(-1)).toMatchObject({ recording_enabled: false });
  });

  it("rolls back a setting the server refused", async () => {
    fakeApi({ "PUT /api/me/settings": () => json({ detail: "bad" }, 422) });
    render(<RecordingSection />);
    await userEvent.click(screen.getByRole("radio", { name: "This device and a cloud copy" }));
    await vi.waitFor(() => expect(useSettings.getState().settings.recording_storage).toBe("local"));
  });

  it("manages container tags with validation and a print link", async () => {
    let tags = [{ id: "t1", marker_id: 2, ingredient: "sugar", label: "", tare_g: null }];
    fakeApi({
      "GET /api/me/container-tags": () => tags,
      "PUT /api/me/container-tags/5": async (_u, r) => {
        const b = await r.json();
        tags = [...tags, { id: "t2", ...b }];
        return { id: "t2", ...b };
      },
    });
    render(<TagsSection />);
    expect(await screen.findByText("sugar")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Marker number"), "77");
    await userEvent.type(screen.getByLabelText("What's in it"), "flour");
    await userEvent.click(screen.getByRole("button", { name: "Add tag" }));
    expect(screen.getByRole("alert")).toHaveTextContent("Marker numbers go from 0 to 49.");
    await userEvent.clear(screen.getByLabelText("Marker number"));
    await userEvent.type(screen.getByLabelText("Marker number"), "5");
    await userEvent.click(screen.getByRole("button", { name: "Add tag" }));
    expect(await screen.findByText("flour")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Print markers/ })).toHaveAttribute("href", "/api/markers.pdf?size_mm=50");
  });

  it("adds pantry items and edits staples", async () => {
    let pantry = [{ id: "p1", name: "eggs", norm_name: "egg" }];
    const staplePuts: unknown[] = [];
    fakeApi({
      "GET /api/me/pantry": () => pantry,
      "POST /api/me/pantry": async (_u, r) => {
        const b = await r.json();
        pantry = [...pantry, { id: "p2", name: b.name, norm_name: b.name }];
        return json(pantry.at(-1), 201);
      },
      "GET /api/me/staples": () => ({ staples: ["water", "salt", "ice"] }),
      "PUT /api/me/staples": async (_u, r) => {
        const b = await r.json();
        staplePuts.push(b);
        return b;
      },
    });
    render(<PantrySection />);
    expect(await screen.findByText("eggs")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Search or add an ingredient"), "flour{Enter}");
    expect(await within(screen.getByRole("list", { name: "Pantry" })).findByText("flour")).toBeInTheDocument();
    await userEvent.click(await screen.findByRole("button", { name: "Remove staple ice" }));
    expect(staplePuts.at(-1)).toEqual({ staples: ["water", "salt"] });
    await userEvent.type(screen.getByLabelText("Add a staple"), "Oil{Enter}");
    expect(staplePuts.at(-1)).toEqual({ staples: ["water", "salt", "oil"] });
  });

  it("walks through calibration: tare, known weight, done", async () => {
    const cmds: unknown[] = [];
    fakeApi({
      "POST /api/scale/command": async (_u, r) => {
        const b = await r.json();
        cmds.push(b);
        if (b.command === "calibrate" && b.grams === 5) return { ok: false, simulated: true, error: "NO_LOAD", message: "Nothing heavy enough is on the platform.", data: {} };
        return { ok: true, simulated: true, error: null, message: b.command === "tare" ? "Scale zeroed." : "Calibration saved.", data: {} };
      },
    });
    render(<CalibrationWizard open onClose={() => {}} />);
    await userEvent.click(screen.getByRole("button", { name: "Start" }));
    await userEvent.click(screen.getByRole("button", { name: "Zero the scale" }));
    expect(await screen.findByText("Scale zeroed.")).toBeInTheDocument();
    const g = screen.getByLabelText("Its weight in grams");
    await userEvent.clear(g);
    await userEvent.type(g, "5");
    await userEvent.click(screen.getByRole("button", { name: "Save calibration" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Nothing heavy enough");
    await userEvent.clear(g);
    await userEvent.type(g, "500");
    await userEvent.click(screen.getByRole("button", { name: "Save calibration" }));
    expect(await screen.findByText(/Done. Take the weight off/)).toBeInTheDocument();
    expect(cmds).toEqual([
      { command: "tare", sim: true, grams: null },
      { command: "calibrate", sim: true, grams: 5 },
      { command: "calibrate", sim: true, grams: 500 },
    ]);
  });

  it("needs DELETE typed before deleting all data", async () => {
    const del = vi.fn(() => new Response(null, { status: 204 }));
    fakeApi({ "POST /api/me/delete-data": del });
    const assign = vi.fn();
    vi.stubGlobal("location", { ...location, assign });
    render(<DataSection />);
    expect(screen.getByRole("link", { name: /Export my data/ })).toHaveAttribute("href", "/api/me/export");
    await userEvent.click(screen.getByRole("button", { name: "Delete all my data" }));
    const go = screen.getByRole("button", { name: "Delete everything" });
    expect(go).toBeDisabled();
    await userEvent.type(screen.getByLabelText("Type DELETE to confirm"), "DELETE");
    await userEvent.click(go);
    await vi.waitFor(() => expect(assign).toHaveBeenCalledWith("/"));
    expect(del).toHaveBeenCalled();
    vi.unstubAllGlobals();
  });
});

describe("profile", () => {
  it("shows the account, signs out, and needs the password to delete", async () => {
    useAuth.setState({ user: { id: "u", email: "cook@example.com", display_name: "", is_admin: false }, checked: true });
    fakeApi({
      "POST /api/auth/delete-account": () => json({ detail: "That password is not right." }, 403),
      "POST /api/auth/logout": () => new Response(null, { status: 204 }),
    });
    render(<MemoryRouter initialEntries={["/profile"]}><Routes><Route path="/profile" element={<Profile />} /><Route path="/signin" element={<h1>Sign in page</h1>} /></Routes></MemoryRouter>);
    expect(screen.getByText("cook@example.com")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Delete account" }));
    await userEvent.type(screen.getByLabelText("Password"), "wrong");
    await userEvent.click(screen.getByRole("button", { name: "Delete my account" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("That password is not right.");
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    await userEvent.click(screen.getByRole("button", { name: "Sign out" }));
    expect(await screen.findByRole("heading", { name: "Sign in page" })).toBeInTheDocument();
  });
});
