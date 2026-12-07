// Keelstone: test users are created through the public registration endpoint; the official
// template used a private endpoint that the Keelstone backend does not expose.
import {
  AuthService,
  InvitationsService,
  OrganizationsService,
} from "../../src/client"
import { client } from "../../src/client/client.gen"

client.setConfig({
  baseURL: `${process.env.VITE_API_URL}`,
})

export const createUser = async ({
  email,
  password,
}: {
  email: string
  password: string
}) => {
  const user = { email, password, full_name: "Test User" }
  // Registration answers the same for every address (no account enumeration), so it does
  // not return the user: the helper returns what it registered.
  await AuthService.register({ body: user, throwOnError: true })
  return { email, full_name: user.full_name }
}

// Keelstone: the frontend has no form for it yet; the API sends the link to a registered address.
export const requestSignInLink = async (email: string) => {
  await AuthService.requestMagicLink({ body: { email }, throwOnError: true })
}

// Keelstone: the frontend has no form to invite yet; an owner creates a team organization and
// invites `email` through the API, which e-mails the link.
export const inviteToNewOrganization = async ({
  owner,
  email,
  name,
}: {
  owner: { email: string; password: string }
  email: string
  name: string
}) => {
  const { data: tokens } = await AuthService.login({
    body: { username: owner.email, password: owner.password },
    throwOnError: true,
  })
  const headers = { Authorization: `Bearer ${tokens.access_token}` }
  const { data: organization } = await OrganizationsService.createOrganization({
    body: { name },
    headers,
    throwOnError: true,
  })
  await InvitationsService.createInvitation({
    path: { org_id: organization.id },
    body: { email, role: "member" },
    headers: { ...headers, "X-Organization-Id": organization.id },
    throwOnError: true,
  })
  return organization
}

// Keelstone: an organization of `owner` named `name`, created once: later runs on the same
// database find it (organizations.spec.ts switches to it).
export const ensureOrganization = async ({
  owner,
  name,
}: {
  owner: { email: string; password: string }
  name: string
}) => {
  const { data: tokens } = await AuthService.login({
    body: { username: owner.email, password: owner.password },
    throwOnError: true,
  })
  const headers = { Authorization: `Bearer ${tokens.access_token}` }
  const { data: list } = await OrganizationsService.listOrganizations({
    headers,
    throwOnError: true,
  })
  if (list.items.some((organization) => organization.name === name)) return
  await OrganizationsService.createOrganization({
    body: { name },
    headers,
    throwOnError: true,
  })
}
