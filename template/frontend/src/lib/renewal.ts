// Keelstone: one renewal of the session at a time across the tabs of the browser. The tabs share
// the session cookies, and their access tokens expire at the same instant: without coordination
// each tab renews with the same refresh token, and the API accepts the siblings of a renewal
// only within a short grace window. The tabs take turns (Web Locks API); a tab whose turn comes
// after another tab renewed, since its own request failed, reuses those cookies.

export const RENEWAL_LOCK = "session_renewal"
export const RENEWED_AT = "session_renewed_at"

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
}

export async function renewOnce(
  renew: () => Promise<unknown>,
  { since, locks, storage, now = Date.now }: RenewalOptions,
): Promise<void> {
  const turn = async () => {
    if (Number(storage.getItem(RENEWED_AT) ?? 0) >= since) return
    await renew()
    storage.setItem(RENEWED_AT, String(now()))
  }
  if (!locks) return turn()
  return locks.request(RENEWAL_LOCK, turn)
}
