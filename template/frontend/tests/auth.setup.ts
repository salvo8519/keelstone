import { test as setup } from "@playwright/test"
import {
  firstSuperuser,
  firstSuperuserPassword,
  SECOND_ORGANIZATION,
} from "./config.ts"
import { createUser, ensureOrganization } from "./utils/privateApi"
import { randomEmail, randomPassword } from "./utils/random"

const authFile = "playwright/.auth/user.json"

setup("authenticate", async ({ page }) => {
  await page.goto("/login")
  await page.getByTestId("email-input").fill(firstSuperuser)
  await page.getByTestId("password-input").fill(firstSuperuserPassword)
  await page.getByRole("button", { name: "Log In" }).click()
  await page.waitForURL("/")
  await page.context().storageState({ path: authFile })
})

// Keelstone: more users than a page of the admin page holds (10), for "Pages of users are read
// from the API" (admin.spec.ts). Created before the tests run, so they never push the user a
// test has just created off the first page.
const PAGINATION_USERS = 11

setup("users for the pages of the admin page", async () => {
  for (let i = 0; i < PAGINATION_USERS; i++) {
    await createUser({ email: randomEmail(), password: randomPassword() })
  }
})

// Keelstone: a second organization of the administrator, for the switch of organizations.spec.ts.
setup("a second organization of the administrator", async () => {
  await ensureOrganization({
    owner: { email: firstSuperuser, password: firstSuperuserPassword },
    name: SECOND_ORGANIZATION,
  })
})
