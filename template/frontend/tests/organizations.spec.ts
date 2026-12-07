// Keelstone: the members of the active organization are read a page at a time from the API
// (skip and limit). The page read the first 50, the default limit of the API, and showed no
// more.
import { expect, type Page, type Response, test } from "@playwright/test"
import { firstSuperuser, SECOND_ORGANIZATION } from "./config.ts"

/** The answer of a first page of members, of any organization or of `organizationId`. */
function firstMembersPage(page: Page, organizationId?: string) {
  return page.waitForResponse((response: Response) => {
    const url = new URL(response.url())
    const match = url.pathname.match(/\/orgs\/([^/]+)\/members$/)
    return (
      !!match &&
      (organizationId === undefined || match[1] === organizationId) &&
      url.searchParams.get("skip") === "0" &&
      url.searchParams.get("limit") === "10" &&
      response.ok()
    )
  })
}

const organizationOf = (response: Response) =>
  new URL(response.url()).pathname.match(/\/orgs\/([^/]+)\//)?.[1]

test("The members of the active organization are read a page at a time", async ({
  page,
}) => {
  const members = firstMembersPage(page)
  await page.goto("/organizations")
  await members
  await expect(
    page.getByRole("row").filter({ hasText: firstSuperuser }),
  ).toBeVisible()
})

test("Another organization starts from its own first page of members", async ({
  page,
}) => {
  const first = firstMembersPage(page)
  await page.goto("/organizations")
  const shown = organizationOf(await first)

  // The second organization of the setup project; the personal one is active at sign-in.
  const next = page.waitForResponse((response: Response) => {
    const url = new URL(response.url())
    return (
      url.pathname.endsWith("/members") &&
      organizationOf(response) !== shown &&
      url.searchParams.get("skip") === "0" &&
      response.ok()
    )
  })
  await page
    .getByRole("listitem")
    .filter({ hasText: SECOND_ORGANIZATION })
    .getByRole("button", { name: "Make active" })
    .click()
  await next
  await expect(
    page.getByRole("heading", { name: `Members of ${SECOND_ORGANIZATION}` }),
  ).toBeVisible()
  await expect(
    page.getByRole("row").filter({ hasText: firstSuperuser }),
  ).toBeVisible()
})
