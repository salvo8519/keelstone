// Keelstone: the members of the active organization are read a page at a time from the API
// (skip and limit). The page read the first 50, the default limit of the API, and showed no
// more.
import { expect, test } from "@playwright/test"
import { firstSuperuser } from "./config.ts"

test("The members of the active organization are read a page at a time", async ({
  page,
}) => {
  const members = page.waitForResponse((response) => {
    const url = new URL(response.url())
    return (
      /\/orgs\/[^/]+\/members$/.test(url.pathname) &&
      url.searchParams.get("skip") === "0" &&
      url.searchParams.get("limit") === "10" &&
      response.ok()
    )
  })
  await page.goto("/organizations")
  await members
  await expect(
    page.getByRole("row").filter({ hasText: firstSuperuser }),
  ).toBeVisible()
})
