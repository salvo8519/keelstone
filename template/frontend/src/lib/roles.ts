// Keelstone: roles of a member in an organization (OrgRole in the backend) and their labels, one
// source for every screen that shows a role.
import { N_, t } from "@/i18n"

export const ROLE_LABELS: Readonly<Record<string, string>> = {
  owner: N_("Owner"),
  // "Administrator", the label of the role; "Admin" is the navigation entry, which Italian
  // translates as the area ("Amministrazione").
  admin: N_("Administrator"),
  member: N_("Member"),
  viewer: N_("Viewer"),
}

/** The translated label of a role in an organization; an unknown role is shown as it is. */
export const roleLabel = (role: string): string => t(ROLE_LABELS[role] ?? role)
