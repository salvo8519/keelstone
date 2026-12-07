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

const { QueryClient, QueryObserver } = await import("@tanstack/react-query")
const {
  ORGANIZATION_HEADER,
  onOrganization,
  requestOrganization,
  session,
  settleActiveOrganization,
  tenantQueryKey,
  tenantQueryOptions,
} = await import("./session.ts")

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

  test("forgets an organization still absent from a fresh list", async () => {
    let calls = 0
    let invalidated = 0
    const unsubscribe = session.subscribe(() => calls++)
    session.setActiveOrganization("gone")
    const forgotten = await settleActiveOrganization(
      ["org-1"],
      async () => ["org-1"],
      () => invalidated++,
    )
    assert.equal(forgotten, true)
    assert.equal(session.activeOrganization(), null)
    assert.deepEqual([calls, invalidated], [2, 1])
    unsubscribe()
  })

  test("keeps an organization created in another tab, found by a fresh list", async () => {
    let reloads = 0
    let invalidated = 0
    session.setActiveOrganization("new-in-other-tab")
    const forgotten = await settleActiveOrganization(
      ["org-1"],
      async () => {
        reloads++
        return ["org-1", "new-in-other-tab"]
      },
      () => invalidated++,
    )
    assert.equal(forgotten, false)
    assert.equal(session.activeOrganization(), "new-in-other-tab")
    assert.deepEqual([reloads, invalidated], [1, 0])
  })

  test("keeps a current organization, no choice, or a choice made meanwhile", async () => {
    let reloads = 0
    const reload = async () => {
      reloads++
      session.setActiveOrganization("chosen-meanwhile")
      return [] as string[]
    }
    assert.equal(await settleActiveOrganization([], reload, () => {}), false)
    session.setActiveOrganization("org-1")
    assert.equal(
      await settleActiveOrganization(["org-1"], reload, () => {}),
      false,
    )
    assert.equal(reloads, 0, "nothing to reload")
    session.setActiveOrganization("gone")
    assert.equal(await settleActiveOrganization([], reload, () => {}), false)
    assert.equal(session.activeOrganization(), "chosen-meanwhile")
  })
})

describe("requests of an organization", () => {
  beforeEach(() => stored.clear())

  test("carry the organization they captured, not the active one", () => {
    const options = onOrganization("org-x")
    assert.deepEqual(options.headers, { [ORGANIZATION_HEADER]: "org-x" })
    assert.equal(requestOrganization(undefined, "org-x", "org-y"), "org-x")
    assert.equal(requestOrganization(undefined, null, "org-y"), null)
    assert.equal(requestOrganization("org-h", "org-x", "org-y"), "org-h")
    assert.equal(requestOrganization(undefined, undefined, "org-y"), "org-y")
  })

  test("stop after a sign-out, when a request would only answer 401", () => {
    session.markSignedIn()
    const fetch = async () => []
    assert.equal(tenantQueryOptions(["k"], "org-x", fetch).enabled, true)
    session.signOut()
    assert.equal(tenantQueryOptions(["k"], "org-x", fetch).enabled, false)
  })

  // The backend answers with the data of the organization its header names; the header is
  // chosen as the interceptor of src/main.tsx chooses it.
  const backend = async (options: {
    organization?: string | null
    headers?: Record<string, string>
  }) => {
    const organization = requestOrganization(
      options.headers?.[ORGANIZATION_HEADER],
      options.organization,
      session.activeOrganization(),
    )
    return [`key of ${organization}`]
  }

  for (const [where, switchTo] of [
    ["in this tab", (id: string) => session.setActiveOrganization(id)],
    [
      "in another tab",
      (id: string) => {
        stored.set("active_organization_id", id)
        fromAnotherTab("active_organization_id")
      },
    ],
  ] as const) {
    test(`never cache another organization's data, after a switch ${where}`, async () => {
      session.markSignedIn()
      session.setActiveOrganization("org-x")
      const client = new QueryClient()
      const options = (organizationId: string) =>
        tenantQueryOptions(["api-keys"], organizationId, backend)
      // The screen shows org-x; its query is active.
      let shown = "org-x"
      const observer = new QueryObserver(client, options(shown))
      const unsubscribe = observer.subscribe(() => {})
      await client.fetchQuery(options(shown))
      // The switch invalidates at once (switchTo, a focus refetch in the other case); the
      // screen renders the new organization a microtask later.
      switchTo("org-y")
      const refetch = client.invalidateQueries()
      await Promise.resolve()
      shown = "org-y"
      observer.setOptions(options(shown))
      await refetch
      await client.fetchQuery(options(shown))
      assert.deepEqual(
        client.getQueryData(tenantQueryKey(["api-keys"], "org-x")),
        ["key of org-x"],
      )
      assert.deepEqual(
        client.getQueryData(tenantQueryKey(["api-keys"], "org-y")),
        ["key of org-y"],
      )
      unsubscribe()
      client.clear()
    })
  }
})
