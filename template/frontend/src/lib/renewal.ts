// Keelstone: one renewal of the session at a time across the tabs of the browser. The tabs share
// the session cookies, and their access tokens expire at the same instant: without coordination
// each tab renews with the same refresh token, and the API accepts the siblings of a renewal
// only within a short grace window. The tabs take turns (Web Locks API); a tab whose turn comes
// after another tab renewed, since its own request failed, reuses those cookies.

export const RENEWAL_LOCK = "session_renewal"
export const RENEWED_AT = "session_renewed_at"
// A renewal that has not answered by then fails, so that a hung API does not hold the lock, and
// with it every tab, for ever.
export const RENEWAL_TIMEOUT_MS = 15_000

export interface RenewalLocks {
  request<T>(name: string, callback: () => Promise<T>): Promise<T>
}

export interface RenewalOptions {
  /** When the request that needs the renewal was refused (milliseconds since the epoch). */
  since: number
  /** The browser's locks; without them (an old browser) the tab renews on its own. */
  locks?: RenewalLocks
  storage: Pick<Storage, "getItem" | "setItem">
  now?: () => number
  timeoutMs?: number
}

// Storage may refuse to answer (privacy modes, a full quota): the tab then decides alone.
function renewedAt(storage: RenewalOptions["storage"]): number {
  try {
    return Number(storage.getItem(RENEWED_AT) ?? 0)
  } catch {
    return 0
  }
}

function recordRenewal(storage: RenewalOptions["storage"], at: number): void {
  try {
    storage.setItem(RENEWED_AT, String(at))
  } catch {
    // The renewal succeeded; only the other tabs lose the hint.
  }
}

function timeout(signal: AbortSignal): Promise<never> {
  return new Promise((_, reject) => {
    signal.addEventListener("abort", () => reject(signal.reason), {
      once: true,
    })
  })
}

export async function renewOnce(
  renew: (signal: AbortSignal) => Promise<unknown>,
  {
    since,
    locks,
    storage,
    now = Date.now,
    timeoutMs = RENEWAL_TIMEOUT_MS,
  }: RenewalOptions,
): Promise<void> {
  const turn = async () => {
    if (renewedAt(storage) >= since) return
    const signal = AbortSignal.timeout(timeoutMs)
    await Promise.race([renew(signal), timeout(signal)])
    recordRenewal(storage, now())
  }
  if (!locks) return turn()
  return locks.request(RENEWAL_LOCK, turn)
}

/** Only the API refusing the renewal (401) ends the session; an error of the server (5xx, a busy
 * database) or of the network leaves it, and the request fails on its own. */
export function renewalEndsSession(error: unknown): boolean {
  const response = (error as { response?: { status?: number } } | null)
    ?.response
  return response?.status === 401
}
