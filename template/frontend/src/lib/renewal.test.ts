// Keelstone: unit tests of the renewal shared by the tabs (bun test ./src).
import assert from "node:assert/strict"
import { describe, test } from "node:test"

import { RENEWED_AT, type RenewalLocks, renewOnce } from "./renewal.ts"

// One lock for every tab, as the browser's: each callback waits for the previous one.
function sharedLock(): RenewalLocks {
  let tail: Promise<unknown> = Promise.resolve()
  return {
    request<T>(_name: string, callback: () => Promise<T>): Promise<T> {
      const turn = tail.then(callback)
      tail = turn.catch(() => undefined)
      return turn
    },
  }
}

function memoryStorage() {
  const values = new Map<string, string>()
  return {
    getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => void values.set(key, value),
  }
}

describe("renewOnce", () => {
  test("renews once for tabs refused at the same moment", async () => {
    const locks = sharedLock()
    const storage = memoryStorage()
    let clock = 1_000
    let renewals = 0
    const renew = async () => {
      renewals += 1
    }
    const now = () => ++clock
    await Promise.all(
      [1, 2, 3].map(() =>
        renewOnce(renew, { since: 1_000, locks, storage, now }),
      ),
    )
    assert.equal(renewals, 1)
    assert.equal(storage.getItem(RENEWED_AT), "1001")
  })

  test("renews again for a request refused after the last renewal", async () => {
    const locks = sharedLock()
    const storage = memoryStorage()
    let renewals = 0
    const renew = async () => {
      renewals += 1
    }
    await renewOnce(renew, { since: 1_000, locks, storage, now: () => 1_001 })
    await renewOnce(renew, { since: 2_000, locks, storage, now: () => 2_001 })
    assert.equal(renewals, 2)
  })

  test("a failed renewal is not taken for a renewal by the next tab", async () => {
    const locks = sharedLock()
    const storage = memoryStorage()
    let attempts = 0
    const failing = async () => {
      attempts += 1
      throw new Error("refused")
    }
    const results = await Promise.allSettled(
      [1, 2].map(() => renewOnce(failing, { since: 1_000, locks, storage })),
    )
    assert.deepEqual(
      results.map((result) => result.status),
      ["rejected", "rejected"],
    )
    assert.equal(attempts, 2)
    assert.equal(storage.getItem(RENEWED_AT), null)
  })

  test("renews on its own without the locks of the browser", async () => {
    let renewals = 0
    await renewOnce(
      async () => {
        renewals += 1
      },
      { since: 1_000, storage: memoryStorage() },
    )
    assert.equal(renewals, 1)
  })
})
