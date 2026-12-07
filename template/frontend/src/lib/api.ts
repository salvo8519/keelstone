// Keelstone: where the API is, and which of its routes a request goes to. The client sends
// absolute URLs (VITE_API_URL plus the route), and the API may sit behind a reverse proxy under
// a path of its own (https://example.com/backend), so a request is recognised by its route
// inside the API, never by its full URL or path.

// `import.meta.env` is set by Vite; the unit tests (bun test) run without it.
export const API_URL: string = import.meta.env?.VITE_API_URL ?? ""

/** The prefix of every route of the API (FastAPI's API_V1_STR). */
export const API_PREFIX = "/api/v1"

declare module "axios" {
  interface AxiosRequestConfig {
    /** The renewal of the session itself: its 401 ends the session, it is never renewed. */
    sessionRenewal?: boolean
    /** Sent again once after a renewal (src/main.tsx). */
    _renewed?: boolean
    /** The organization the request acts on, captured by onOrganization (src/lib/session.ts). */
    organization?: string | null
  }
}

/**
 * The route of `url` inside the API (`/api/v1/auth/login`), without the API's own path; an
 * empty string for a request to another host, which is no route of this API.
 */
export function apiRoute(
  url: unknown,
  apiUrl: string = API_URL,
  origin: string = window.location.origin,
): string {
  const api = new URL(apiUrl || "/", origin)
  const target = new URL(String(url), origin)
  if (target.origin !== api.origin) return ""
  const base = api.pathname.replace(/\/+$/, "")
  const path = target.pathname
  return base && path.startsWith(`${base}/`) ? path.slice(base.length) : path
}

// Requests that present a credential of their own: a password, the token of a link sent by
// e-mail, a single sign-on code. Their 401 refuses that credential, not the session of the
// browser, which is neither renewed nor ended; the page shows the refusal.
const CREDENTIAL_ROUTES = [
  "/auth/login",
  "/auth/magic-link/",
  "/auth/password-reset/",
  "/auth/email/confirm",
  "/oauth/exchange",
].map((route) => `${API_PREFIX}${route}`)

export const presentsCredential = (
  url: unknown,
  apiUrl?: string,
  origin?: string,
): boolean => {
  const route = apiRoute(url, apiUrl, origin)
  return CREDENTIAL_ROUTES.some((prefix) => route.startsWith(prefix))
}
