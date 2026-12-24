// Keelstone: the state of an API key, one rule for every screen that lists keys. It follows
// ApiKey.usable_at in the backend: a key authenticates until it is revoked or expires; a rotated
// key keeps authenticating until the end of its grace period (revoked_at in the future).
import { DAY_MS } from "@/lib/durations"

export type ApiKeyState = "active" | "rotating" | "expired" | "revoked"

interface KeyLifetime {
  revoked_at?: string | null
  expires_at?: string | null
  created_by_user_id?: string | null
}

const passed = (moment: string | null | undefined, now: number): boolean =>
  !!moment && new Date(moment).getTime() <= now

/** The state of `key` at `now` (milliseconds). */
export const apiKeyState = (
  key: KeyLifetime,
  now = Date.now(),
): ApiKeyState => {
  if (passed(key.revoked_at, now)) return "revoked"
  if (passed(key.expires_at, now)) return "expired"
  if (key.revoked_at) return "rotating"
  return "active"
}

/** Whether a key in `state` still authenticates. */
export const authenticates = (state: ApiKeyState): boolean =>
  state === "active" || state === "rotating"

/**
 * The keys `userId` created that still authenticate. Keys belong to the organization and stay
 * active when their creator's access is suspended: the members screen lists them for a decision.
 */
export const usableKeysCreatedBy = <K extends KeyLifetime>(
  keys: readonly K[],
  userId: string,
  now = Date.now(),
): K[] =>
  keys.filter(
    (key) =>
      key.created_by_user_id === userId && authenticates(apiKeyState(key, now)),
  )

/** Whole days since `createdAt` at `now` (milliseconds). */
export const ageInDays = (createdAt: string, now = Date.now()): number =>
  Math.max(0, Math.floor((now - new Date(createdAt).getTime()) / DAY_MS))

/**
 * Whether a key that still authenticates expires within `warningDays` (the policy's
 * expiry_warning_days, the first reminder of its managers).
 */
export const expiresSoon = (
  key: KeyLifetime,
  warningDays: number,
  now = Date.now(),
): boolean =>
  !!key.expires_at &&
  authenticates(apiKeyState(key, now)) &&
  new Date(key.expires_at).getTime() - now <= warningDays * DAY_MS
