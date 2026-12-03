// @vitest-environment jsdom
import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AppRoutes } from "./App";
import { APP_NAME } from "./config";
import { AUTH_CHECK_TIMEOUT_MS, useAuth } from "./state/auth";
import { useToasts } from "./state/toasts";
import { Captions, Toasts } from "./ui/feedback";
import { TopBar } from "./ui/TopBar";

afterEach(() => {
  vi.restoreAllMocks();
  useAuth.setState({ user: null, checked: false, unreachable: false });
  vi.useRealTimers();
});

describe("app shell", () => {
  it("shows the app name centred with settings and profile links", () => {
    render(<MemoryRouter><TopBar /></MemoryRouter>);
    expect(screen.getByRole("link", { name: APP_NAME })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Settings" })).toHaveAttribute("href", "/settings");
    expect(screen.getByRole("link", { name: "Profile" })).toHaveAttribute("href", "/profile");
  });

  it("sends signed-out users to sign in", () => {
    useAuth.setState({ user: null, checked: true });
    render(<MemoryRouter initialEntries={["/"]}><AppRoutes /></MemoryRouter>);
    expect(screen.getByRole("heading", { name: `Sign in to ${APP_NAME}` })).toBeInTheDocument();
  });

  it("shows home for a signed-in user", () => {
    useAuth.setState({ user: { id: "u1", email: "a@b.c", display_name: "", is_admin: false } as never, checked: true });
    render(<MemoryRouter initialEntries={["/"]}><AppRoutes pages={{ home: <h1>My home</h1> }} /></MemoryRouter>);
    expect(screen.getByRole("heading", { name: "My home" })).toBeInTheDocument();
  });

  it("shows a server error on a failed sign in", async () => {
    useAuth.setState({ user: null, checked: true });
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify({ detail: "Wrong email or password." }), { status: 401, headers: { "content-type": "application/json" } }),
    );
    render(<MemoryRouter initialEntries={["/signin"]}><AppRoutes /></MemoryRouter>);
    await userEvent.type(screen.getByLabelText("Email"), "a@b.c");
    await userEvent.type(screen.getByLabelText("Password"), "nope");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Wrong email or password.");
  });
});

describe("feedback", () => {
  it("renders captions for both speakers, newest last", () => {
    render(<Captions lines={[{ t: 1, who: "assistant", text: "Add the flour." }, { t: 2, who: "you", text: "done" }]} />);
    const items = screen.getAllByRole("listitem");
    expect(items).toHaveLength(2);
    expect(items[1]).toHaveTextContent("You");
    expect(items[1]).toHaveTextContent("done");
  });

  it("shows and dismisses toasts", async () => {
    render(<Toasts />);
    act(() => useToasts.getState().show("Saved", "info"));
    expect(await screen.findByText("Saved")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Dismiss" }));
    expect(screen.queryByText("Saved")).not.toBeInTheDocument();
  });
});

describe("auth race", () => {
  it("a late startup 'who am I' answer doesn't sign out someone who just signed up", async () => {
    let release: ((r: Response) => void) | null = null;
    vi.spyOn(globalThis, "fetch").mockImplementation(
      () => new Promise<Response>((r) => { release = r; }),
    );
    useAuth.setState({ user: null, checked: false });
    const pending = useAuth.getState().load();
    useAuth.getState().setUser({ id: "u1", email: "a@b.c", display_name: "", is_admin: false } as never);
    await vi.waitFor(() => expect(release).not.toBeNull());
    release!(new Response(JSON.stringify({ detail: "Not signed in." }), { status: 401, headers: { "content-type": "application/json" } }));
    await pending;
    expect(useAuth.getState().user?.id).toBe("u1");
  });

  it("says the server isn't answering instead of spinning forever, and retries", async () => {
    vi.useFakeTimers();
    vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const signal = (input as Request).signal;
      return new Promise((_, reject) => signal.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError"))));
    });
    render(<MemoryRouter initialEntries={["/"]}><AppRoutes pages={{ home: <h1>My home</h1> }} /></MemoryRouter>);
    const pending = useAuth.getState().load();
    expect(screen.getByRole("status")).toHaveTextContent("Loading…");
    await act(async () => {
      await vi.advanceTimersByTimeAsync(AUTH_CHECK_TIMEOUT_MS);
      await pending;
    });
    expect(screen.getByRole("heading", { name: "The server isn't answering" })).toBeInTheDocument();
    vi.mocked(globalThis.fetch).mockResolvedValue(new Response(JSON.stringify({ id: "u1", email: "a@b.c", display_name: "", is_admin: false }), { status: 200, headers: { "content-type": "application/json" } }));
    vi.useRealTimers();
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("heading", { name: "My home" })).toBeInTheDocument();
  });
});
