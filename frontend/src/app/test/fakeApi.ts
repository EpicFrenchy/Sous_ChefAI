import { vi } from "vitest";

export type Handler = (url: URL, init: Request) => unknown | Response | Promise<unknown | Response>;

/** Replace fetch with a router: ``"GET /api/x": handler``. Unmatched requests get a 404. */
export function fakeApi(routes: Record<string, Handler>) {
  const calls: string[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
    const req = input instanceof Request ? input : new Request(String(input), init);
    const url = new URL(req.url);
    const key = `${req.method} ${url.pathname}`;
    calls.push(`${key}${url.search}`);
    const h = routes[key];
    if (!h) return new Response(JSON.stringify({ detail: "Not found" }), { status: 404, headers: { "content-type": "application/json" } });
    const out = await h(url, req);
    if (out instanceof Response) return out;
    return new Response(JSON.stringify(out ?? null), { status: 200, headers: { "content-type": "application/json" } });
  });
  return calls;
}

export function card(id: string, title: string, extra: Record<string, unknown> = {}) {
  return {
    id, title, canonical_name: title, categories: ["dessert"], tags: [], servings: 4, total_time_minutes: 45,
    ingredient_count: 6, updated_at: "2026-11-01T10:00:00Z", version: 1, variant_of: null, match_pct: null, missing: null, ...extra,
  };
}
