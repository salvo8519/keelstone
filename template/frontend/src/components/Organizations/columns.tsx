import type { ColumnDef } from "@tanstack/react-table"

import type { ApiKeyRead, OrganizationMemberRead } from "@/client"
import type { DataTableFeatures } from "@/components/Common/DataTable"
import { Badge } from "@/components/ui/badge"
import { t } from "@/i18n"
import { usableKeysCreatedBy } from "@/lib/apiKeys"
import { managesMember } from "@/lib/organizations"
import { roleLabel } from "@/lib/roles"
import { MemberAccessAction, MemberAccessStatus } from "./MemberAccess"
import { MemberApiKeys } from "./MemberApiKeys"

/**
 * Who looks at the list: their id and their role in the organization, and the organization's API
 * keys when they may manage them (owners and administrators), to show what each member created.
 */
export interface MemberViewer {
  id: string | undefined
  role: string | undefined
  organizationId: string
  apiKeys?: ApiKeyRead[]
}

type MemberColumn = ColumnDef<DataTableFeatures, OrganizationMemberRead>

// Keelstone (block B): the organization's API keys each member created that still authenticate.
const apiKeysColumn = (
  organizationId: string,
  keys: ApiKeyRead[],
): MemberColumn => ({
  id: "api-keys",
  header: t("API keys created"),
  cell: ({ row }) => (
    <MemberApiKeys
      organizationId={organizationId}
      keys={usableKeysCreatedBy(keys, row.original.user_id)}
    />
  ),
})

// Keelstone: the access of each member and, for those the viewer manages, the action that
// suspends or resumes it.
export const memberColumns = (viewer: MemberViewer): MemberColumn[] => [
  {
    accessorKey: "full_name",
    header: t("Name"),
    cell: ({ row }) => (
      <span className="font-medium">{row.original.full_name || t("N/A")}</span>
    ),
  },
  {
    accessorKey: "email",
    header: t("Email"),
    cell: ({ row }) => (
      <span className="text-muted-foreground">{row.original.email}</span>
    ),
  },
  {
    accessorKey: "role",
    header: t("Role"),
    cell: ({ row }) => (
      <Badge variant={row.original.role === "owner" ? "default" : "secondary"}>
        {roleLabel(row.original.role)}
      </Badge>
    ),
  },
  {
    id: "access",
    header: t("Access"),
    cell: ({ row }) => <MemberAccessStatus member={row.original} />,
  },
  ...(viewer.apiKeys
    ? [apiKeysColumn(viewer.organizationId, viewer.apiKeys)]
    : []),
  {
    id: "actions",
    header: t("Actions"),
    cell: ({ row }) =>
      viewer.role !== undefined &&
      row.original.user_id !== viewer.id &&
      managesMember(viewer.role, row.original.role) ? (
        <MemberAccessAction member={row.original} />
      ) : null,
  },
]
