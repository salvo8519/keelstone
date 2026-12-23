// Keelstone: which organization the screens show, kept equal to the one requests act on.

interface Organization {
  id: string
  name: string
  is_personal: boolean
}

/**
 * The organization the screens show for the stored choice `storedId`, and the id to store when
 * the requests would otherwise act on another one (`adopt`).
 * - A stored choice: that organization (nothing while it is missing from the list).
 * - No choice: requests without the header act on the personal organization, so it is shown.
 *   Without a personal organization, the first one is stored, so requests and screens agree;
 *   nothing is shown until it is.
 */
export function resolveActiveOrganization<T extends Organization>(
  organizations: readonly T[],
  storedId: string | null,
): { active: T | undefined; adopt: string | null } {
  if (storedId !== null) {
    return {
      active: organizations.find((org) => org.id === storedId),
      adopt: null,
    }
  }
  const personal = organizations.find((org) => org.is_personal)
  if (personal) return { active: personal, adopt: null }
  return { active: undefined, adopt: organizations[0]?.id ?? null }
}

/** The name of `organizationId` (null: the personal organization), for the user. */
export function organizationName(
  organizations: readonly Organization[],
  organizationId: string | null,
): string | undefined {
  return organizations.find((org) =>
    organizationId === null ? org.is_personal : org.id === organizationId,
  )?.name
}

/**
 * Whether the organization `adopt` (resolveActiveOrganization) is stored now, read at the time
 * of writing: only for a signed-in user who has no choice stored. A list cached for a previous
 * account, or a choice made meanwhile in another tab, never overwrites the session.
 */
export const shouldAdopt = (
  adopt: string | null,
  signedIn: boolean,
  storedId: string | null,
): adopt is string => adopt !== null && signedIn && storedId === null

/**
 * Whether a member of role `role` administers the organization: its owners and administrators,
 * who manage its members, keys and links and read its usage (the API decides; this only hides
 * what it would refuse).
 */
export const administersOrganization = (role: string | undefined): boolean =>
  role === "owner" || role === "admin"

/**
 * Whether a member of role `actor` may suspend, resume or remove a member of role `target`: an
 * owner any member, an administrator members and viewers (MemberService in the backend, which
 * decides; this only hides what it would refuse).
 */
export const managesMember = (actor: string, target: string): boolean =>
  actor === "owner" ||
  (actor === "admin" && (target === "member" || target === "viewer"))
