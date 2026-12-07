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

/**
 * The query key of data that belongs to the active organization: `base` followed by the
 * organization, so the cache never answers with another organization's data, and an
 * invalidation of `base` still reaches every organization.
 */
export const tenantQueryKey = (
  base: readonly unknown[],
  organizationId: string | null,
) => [...base, { organization: organizationId }] as const

/**
 * Forgets a stored organization the user no longer belongs to (left, removed, deleted), so the
 * screens and the requests fall back to the personal organization together, and drops the
 * answers cached for it. `organizationIds` are the user's organizations, once loaded.
 */
export function forgetStaleOrganization(
  organizationIds: readonly string[],
  invalidate: () => void,
): boolean {
  const stored = session.activeOrganization()
  if (stored === null || organizationIds.includes(stored)) return false
  session.clearActiveOrganization()
  invalidate()
  return true
}

// The backend header that selects the active organization of a request.
export const ORGANIZATION_HEADER = "X-Organization-Id"

export const isAdmin = (user?: UserRead | null) => user?.role === "admin"
