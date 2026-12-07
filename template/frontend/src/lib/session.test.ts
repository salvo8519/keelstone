// Keelstone: unit tests of the active organization kept by the session (bun test ./src).
import assert from "node:assert/strict"
import { after, beforeEach, describe, test } from "node:test"

// The browser globals the module reads, replaced for the tests and restored after them.
const stored = new Map<string, string>()
const memoryStorage = {
  getItem: (key: string) => stored.get(key) ?? null,
  setItem: (key: string, value: string) => void stored.set(key, value),
  removeItem: (key: string) => void stored.delete(key),
  clear: () => stored.clear(),
  key: (index: number) => [...stored.keys()][index] ?? null,
  get length() {
    return stored.size
  },
} as Storage
const window = new EventTarget()
const saved = {
  localStorage: Object.getOwnPropertyDescriptor(globalThis, "localStorage"),
  addEventListener: Object.getOwnPropertyDescriptor(
    globalThis,
    "addEventListener",
  ),
  removeEventListener: Object.getOwnPropertyDescriptor(
    globalThis,
    "removeEventListener",
  ),
}
const replace = (name: keyof typeof saved, value: unknown) =>
  Object.defineProperty(globalThis, name, {
    value,
    configurable: true,
    writable: true,
  })
replace("localStorage", memoryStorage)
replace("addEventListener", window.addEventListener.bind(window))
replace("removeEventListener", window.removeEventListener.bind(window))

after(() => {
  for (const [name, descriptor] of Object.entries(saved)) {
    if (descriptor) Object.defineProperty(globalThis, name, descriptor)
    else Reflect.deleteProperty(globalThis, name)
  }
})

const { forgetStaleOrganization, session, tenantQueryKey } = await import(
  "./session.ts"
)

/** A change made by another tab: the browser fires "storage" with the key. */
const fromAnotherTab = (key: string | null) =>
  window.dispatchEvent(Object.assign(new Event("storage"), { key }))

describe("the active organization", () => {
  beforeEach(() => stored.clear())

  test("tells its subscribers when it changes, so every screen shows it", () => {
    let calls = 0
    const unsubscribe = session.subscribe(() => calls++)
    session.setActiveOrganization("org-1")
    assert.equal(session.activeOrganization(), "org-1")
    assert.equal(calls, 1)
    session.signOut()
    assert.equal(session.activeOrganization(), null)
    assert.equal(calls, 2)
    unsubscribe()
    session.setActiveOrganization("org-2")
    assert.equal(calls, 2)
  })

  test("follows a change made in another tab, on its own keys only", () => {
    let calls = 0
    const unsubscribe = session.subscribe(() => calls++)
    fromAnotherTab("active_organization_id")
    fromAnotherTab("signed_in")
    fromAnotherTab(null)
    assert.equal(calls, 3)
    fromAnotherTab("language")
    assert.equal(calls, 3)
    unsubscribe()
    fromAnotherTab("active_organization_id")
    assert.equal(calls, 3, "the listener of the window is removed")
  })

  test("keys tenant data by the organization, under the same prefix", () => {
    assert.deepEqual(tenantQueryKey(["api-keys"], "org-1"), [
      "api-keys",
      { organization: "org-1" },
    ])
    assert.notDeepEqual(
      tenantQueryKey(["api-keys"], "org-1"),
      tenantQueryKey(["api-keys"], "org-2"),
    )
    assert.deepEqual(tenantQueryKey(["users"], null), [
      "users",
      { organization: null },
    ])
  })

  test("forgets an organization the user no longer belongs to", () => {
    let calls = 0
    let invalidated = 0
    const unsubscribe = session.subscribe(() => calls++)
    session.setActiveOrganization("gone")
    assert.equal(
      forgetStaleOrganization(["org-1"], () => invalidated++),
      true,
    )
    assert.equal(session.activeOrganization(), null)
    assert.deepEqual([calls, invalidated], [2, 1])
    unsubscribe()
  })

  test("keeps a current organization, or no choice at all", () => {
    let invalidated = 0
    assert.equal(
      forgetStaleOrganization([], () => invalidated++),
      false,
    )
    session.setActiveOrganization("org-1")
    assert.equal(
      forgetStaleOrganization(["org-1", "org-2"], () => invalidated++),
      false,
    )
    assert.equal(session.activeOrganization(), "org-1")
    assert.equal(invalidated, 0)
  })
})
