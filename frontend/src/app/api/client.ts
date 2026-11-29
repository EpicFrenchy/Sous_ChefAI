// Typed API client (types generated from the backend's OpenAPI: `make api-types`).
// Cookies carry the session; unsafe requests echo the CSRF cookie in a header; a 401 triggers one
// refresh attempt, then a retry.
import createClient, { type Middleware } from "openapi-fetch";
import type { paths } from "./schema";

export function readCookie(name: string, cookie: string = typeof document === "undefined" ? "" : document.cookie): string | null {
  for (const part of cookie.split(";")) {
    const [k, ...v] = part.trim().split("=");
    if (k === name) return decodeURIComponent(v.join("="));
  }
  return null;
}

const UNSAFE = new Set(["POST", "PUT", "PATCH", "DELETE"]);

export function csrfHeaders(method: string): Record<string, string> {
  const token = readCookie("csrf_token");
  return UNSAFE.has(method.toUpperCase()) && token ? { "x-csrf-token": token } : {};
}

let refreshing: Promise<boolean> | null = null;

export async function refreshSession(fetchImpl: typeof fetch = fetch): Promise<boolean> {
  refreshing ??= fetchImpl("/api/auth/refresh", { method: "POST", credentials: "include", headers: csrfHeaders("POST") })
    .then((r) => r.ok)
    .catch(() => false)
    .finally(() => setTimeout(() => (refreshing = null), 0));
  return refreshing;
}

/** Listeners for "the session ended" (sign-in screen) and network failures (offline banner). */
export const apiEvents = {
  onUnauthorized: new Set<() => void>(),
  onNetwork: new Set<(ok: boolean) => void>(),
};

const middleware: Middleware = {
  onRequest({ request }) {
    for (const [k, v] of Object.entries(csrfHeaders(request.method))) request.headers.set(k, v);
    return request;
  },
};

async function fetchWithRefresh(input: Request): Promise<Response> {
  const retry = input.clone();
  let res: Response;
  try {
    res = await fetch(input);
    apiEvents.onNetwork.forEach((f) => f(true));
  } catch (e) {
    apiEvents.onNetwork.forEach((f) => f(false));
    throw e;
  }
  const path = new URL(input.url, location.origin).pathname;
  if (res.status === 401 && !path.startsWith("/api/auth/")) {
    if (await refreshSession()) {
      for (const [k, v] of Object.entries(csrfHeaders(retry.method))) retry.headers.set(k, v);
      return fetch(retry);
    }
    apiEvents.onUnauthorized.forEach((f) => f());
  }
  return res;
}

export const api = createClient<paths>({ baseUrl: typeof location !== "undefined" && location.origin !== "null" ? location.origin : "", credentials: "include", fetch: fetchWithRefresh });
api.use(middleware);

/** A user-facing message from an API error body. */
export function errorMessage(err: unknown, fallback = "Something went wrong. Try again."): string {
  if (!err || typeof err !== "object") return fallback;
  const d = (err as { detail?: unknown }).detail;
  if (typeof d === "string") return d;
  if (d && typeof d === "object" && "message" in d && typeof (d as { message: unknown }).message === "string") {
    return (d as { message: string }).message;
  }
  return fallback;
}
