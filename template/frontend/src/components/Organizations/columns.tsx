import type { ColumnDef } from "@tanstack/react-table"

import type { OrganizationMemberRead } from "@/client"
import type { DataTableFeatures } from "@/components/Common/DataTable"
import { Badge } from "@/components/ui/badge"
import { t } from "@/i18n"
import { roleLabel } from "@/lib/roles"

export const memberColumns: ColumnDef<
  DataTableFeatures,
  OrganizationMemberRead
>[] = [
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
]
