import type { InternalAxiosRequestConfig } from "axios"

import type { UserRead } from "@/client"

// Keelstone: the signed-in session in the browser. The access and refresh tokens are HttpOnly
// cookies set by the API: no script in the page can read them, so an injected script cannot
// steal them. This module keeps only what is not secret: whether the user signed in (to route
// without a request) and the active organization.
const SIGNED_IN = "signed_in"
const ACTIVE_ORGANIZATION = "active_organization_id"
const STALE_TOKENS = ["access_token", "refresh_token"]

// Keelstone: whoever shows the active organization subscribes (useActiveOrganizationId, through
// useSyncExternalStore): a change made on one screen, or in another tab, reaches every screen.
const listeners = new Set<() => void>()
const notify = () => {
  for (const listener of listeners) listener()
}
// Keys whose change in another tab concerns the subscribers (null: the storage was cleared).
const SHARED_KEYS: ReadonlySet<string | null> = new Set([
  ACTIVE_ORGANIZATION,
  SIGNED_IN,
  null,
])

export const session = {
  isSignedIn: () => localStorage.getItem(SIGNED_IN) === "1",
  markSignedIn: () => {
    localStorage.setItem(SIGNED_IN, "1")
    // Tokens stored by an earlier version are removed for good.
    for (const key of STALE_TOKENS) localStorage.removeItem(key)
  },
  signOut: () => {
    localStorage.removeItem(SIGNED_IN)
    localStorage.removeItem(ACTIVE_ORGANIZATION)
    for (const key of STALE_TOKENS) localStorage.removeItem(key)
    notify()
  },
  activeOrganization: () => localStorage.getItem(ACTIVE_ORGANIZATION),
  setActiveOrganization: (organizationId: string) => {
    localStorage.setItem(ACTIVE_ORGANIZATION, organizationId)
    notify()
  },
  clearActiveOrganization: () => {
    localStorage.removeItem(ACTIVE_ORGANIZATION)
    notify()
  },
  /** Calls `listener` on every change of the session, in this tab or in another one. */
  subscribe: (listener: () => void) => {
    const onStorage = (event: StorageEvent) => {
      if (SHARED_KEYS.has(event.key)) listener()
    }
    listeners.add(listener)
    globalThis.addEventListener?.("storage", onStorage)
    return () => {
      listeners.delete(listener)
      globalThis.removeEventListener?.("storage", onStorage)
    }
  },
}

// The backend header that selects the organization of a request.
export const ORGANIZATION_HEADER = "X-Organization-Id"

/**
 * Drops every cached answer when another tab signs in or out (`signed_in` changes there, or the
 * storage is cleared): nothing loaded for the previous account is used, or written back, by
 * this tab. Returns the function that stops it.
 */
export function clearOnAccountChange(cache: { clear: () => void }): () => void {
  const onStorage = (event: StorageEvent) => {
    if (event.key === SIGNED_IN || event.key === null) cache.clear()
  }
  globalThis.addEventListener?.("storage", onStorage)
  return () => globalThis.removeEventListener?.("storage", onStorage)
}

/**
 * The query key of data whose answer depends on the organization: `base` followed by the
 * organization, so the cache never mixes organizations, and an invalidation of `base` still
 * reaches every organization.
 */
export const tenantQueryKey = (
  base: readonly unknown[],
  organizationId: string | null,
) => [...base, { organization: organizationId }] as const

/**
 * Options of a request that acts on `organizationId`, the organization the screen shows. It is
 * captured with the request, so the request does not follow a switch made meanwhile (in this
 * tab or another): its answer is cached under the key of that same organization. null is the
 * personal organization, which the backend uses when the header is absent.
 */
export const onOrganization = (organizationId: string | null) =>
  organizationId === null
    ? { organization: null }
    : {
        organization: organizationId,
        headers: { [ORGANIZATION_HEADER]: organizationId },
      }

export type OrganizationOptions = ReturnType<typeof onOrganization>

/**
 * The organization a request acts on (src/main.tsx): its own header when it has one, else the
 * organization it captured (onOrganization), else the active one.
 */
export const requestOrganization = (
  header: string | null | undefined,
  captured: string | null | undefined,
  active: string | null,
): string | null => header ?? (captured === undefined ? active : captured)

/**
 * The request interceptor of the API client (src/main.tsx): sets the organization header from
 * requestOrganization, so a request keeps the organization it captured.
 */
export function withOrganization<C extends InternalAxiosRequestConfig>(
  config: C,
): C {
  const header = config.headers.get(ORGANIZATION_HEADER)
  const organizationId = requestOrganization(
    typeof header === "string" ? header : undefined,
    config.organization,
    session.activeOrganization(),
  )
  if (organizationId) config.headers.set(ORGANIZATION_HEADER, organizationId)
  return config
}

/**
 * A query whose answer depends on the organization: keyed and requested with the same one.
 * Disabled on the render that follows a sign-out in this tab, whose request would only answer
 * 401 (a sign-out in another tab still ends in a 401 and the sign-in page).
 */
export const tenantQueryOptions = <T>(
  base: readonly unknown[],
  organizationId: string | null,
  fetch: (options: OrganizationOptions) => Promise<T>,
) => ({
  queryKey: tenantQueryKey(base, organizationId),
  queryFn: () => fetch(onOrganization(organizationId)),
  enabled: session.isSignedIn(),
})

/**
 * Settles a stored organization that is not among the user's organizations. It may have been
 * created in another tab after the list was loaded, so the list is loaded again first
 * (`reload`); only an organization still absent is forgotten (the user left it, was removed or
 * it was deleted), and the answers cached for it are dropped (`invalidate`). Returns whether it
 * was forgotten; a failed reload keeps the choice.
 */
export async function settleActiveOrganization(
  organizationIds: readonly string[],
  reload: () => Promise<readonly string[]>,
  invalidate: () => void,
): Promise<boolean> {
  const stored = session.activeOrganization()
  if (stored === null || organizationIds.includes(stored)) return false
  let fresh: readonly string[]
  try {
    fresh = await reload()
  } catch {
    // Without a fresh list nothing is known: the choice stays, the next list settles it.
    return false
  }
  // Another choice made during the reload stands.
  if (session.activeOrganization() !== stored || fresh.includes(stored))
    return false
  session.clearActiveOrganization()
  invalidate()
  return true
}

export const isAdmin = (user?: UserRead | null) => user?.role === "admin"
