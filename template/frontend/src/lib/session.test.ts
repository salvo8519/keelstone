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
  clearOnAccountChange,
  onOrganization,
  requestOrganization,
  session,
  settleActiveOrganization,
  tenantQueryKey,
  tenantQueryOptions,
  withOrganization,
} = await import("./session.ts")
type OrganizationOptions = import("./session.ts").OrganizationOptions
const { client: apiClient } = await import("../client/client.gen.ts")
const { ApiKeysService } = await import("../client/sdk.gen.ts")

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

  test("keeps the choice when the fresh list cannot be loaded", async () => {
    let invalidated = 0
    session.setActiveOrganization("unknown-yet")
    const forgotten = await settleActiveOrganization(
      ["org-1"],
      async () => {
        throw new Error("network")
      },
      () => invalidated++,
    )
    assert.equal(forgotten, false)
    assert.equal(session.activeOrganization(), "unknown-yet")
    assert.equal(invalidated, 0)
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

describe("a sign-in or sign-out in another tab", () => {
  test("empties this tab's cache, and nothing else does", () => {
    const client = new QueryClient()
    const stop = clearOnAccountChange(client)
    client.setQueryData(["organizations"], ["of the previous account"])
    fromAnotherTab("language")
    fromAnotherTab("active_organization_id")
    assert.deepEqual(client.getQueryData(["organizations"]), [
      "of the previous account",
    ])
    fromAnotherTab("signed_in")
    assert.equal(client.getQueryData(["organizations"]), undefined)
    client.setQueryData(["organizations"], ["again"])
    fromAnotherTab(null)
    assert.equal(client.getQueryData(["organizations"]), undefined)
    stop()
    client.setQueryData(["organizations"], ["kept"])
    fromAnotherTab("signed_in")
    assert.deepEqual(client.getQueryData(["organizations"]), ["kept"])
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

  test("are disabled after a sign-out in this tab, when a request would only answer 401", () => {
    session.markSignedIn()
    const fetch = async () => []
    assert.equal(tenantQueryOptions(["k"], "org-x", fetch).enabled, true)
    session.signOut()
    assert.equal(tenantQueryOptions(["k"], "org-x", fetch).enabled, false)
  })

  // The requests go through the generated client and the interceptor of src/main.tsx; the
  // backend, an axios adapter, answers with the keys of the organization its header names
  // (none: the personal organization).
  apiClient.setConfig({
    baseURL: "http://api.test",
    adapter: async (config) => ({
      data: [`key of ${config.headers.get(ORGANIZATION_HEADER) ?? "personal"}`],
      status: 200,
      statusText: "OK",
      headers: {},
      config,
    }),
  })
  apiClient.instance.interceptors.request.use(withOrganization)
  const listKeys = async (options: OrganizationOptions) =>
    (await ApiKeysService.listApiKeys(options)).data as unknown as string[]

  const switches = {
    "in this tab": (id: string) => session.setActiveOrganization(id),
    "in another tab": (id: string) => {
      stored.set("active_organization_id", id)
      fromAnotherTab("active_organization_id")
    },
  }
  for (const [from, label] of [
    ["org-x", "key of org-x"],
    [null, "key of personal"],
  ] as const) {
    for (const [where, switchTo] of Object.entries(switches)) {
      test(`never cache another organization's data, from ${from ?? "the personal one"} ${where}`, async () => {
        session.markSignedIn()
        if (from) session.setActiveOrganization(from)
        const client = new QueryClient()
        const options = (organizationId: string | null) =>
          tenantQueryOptions(["api-keys"], organizationId, listKeys)
        // The screen shows `from`; its query is active.
        const observer = new QueryObserver(client, options(from))
        const unsubscribe = observer.subscribe(() => {})
        await client.fetchQuery(options(from))
        // The switch invalidates at once (switchTo, a focus refetch in the other case); the
        // screen renders the new organization a microtask later.
        switchTo("org-y")
        const refetch = client.invalidateQueries()
        await Promise.resolve()
        observer.setOptions(options("org-y"))
        await refetch
        await client.fetchQuery(options("org-y"))
        assert.deepEqual(
          client.getQueryData(tenantQueryKey(["api-keys"], from)),
          [label],
        )
        assert.deepEqual(
          client.getQueryData(tenantQueryKey(["api-keys"], "org-y")),
          ["key of org-y"],
        )
        unsubscribe()
        client.clear()
      })
    }
  }
})
