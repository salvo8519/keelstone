// Keelstone: organizations of the user (tenants) and the members of the active one.
import { keepPreviousData, useQuery } from "@tanstack/react-query"
import { createFileRoute } from "@tanstack/react-router"
import { useState } from "react"

import { MembersService } from "@/client"
import { DataTable } from "@/components/Common/DataTable"
import AddOrganization from "@/components/Organizations/AddOrganization"
import { memberColumns } from "@/components/Organizations/columns"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import useOrganizations from "@/hooks/useOrganizations"
import { t } from "@/i18n"
import { firstPage, offsetQuery } from "@/lib/pagination"
import { roleLabel } from "@/lib/roles"

export const Route = createFileRoute("/_layout/organizations")({
  component: Organizations,
  head: () => ({
    meta: [{ title: t("Organizations") }],
  }),
})

// Keelstone: one page of members at a time, paged by the API (skip and limit). The list read
// the first 50 members, the default limit of the API, so the others were never listed.
function Members({ organizationId }: { organizationId: string }) {
  const [pagination, setPagination] = useState(firstPage)
  const query = offsetQuery(pagination)
  const { data, isPlaceholderData } = useQuery({
    // Tenant data: the organization is in the path and in the key.
    queryKey: ["organizations", organizationId, "members", query],
    queryFn: async () =>
      (
        await MembersService.listMembers({
          path: { org_id: organizationId },
          query,
        })
      ).data,
    placeholderData: keepPreviousData,
  })
  return (
    <DataTable
      columns={memberColumns}
      data={data?.items ?? []}
      serverPagination={{
        pagination,
        onPaginationChange: setPagination,
        rowCount: data?.total ?? 0,
        loading: isPlaceholderData,
      }}
    />
  )
}

function Organizations() {
  const { organizations, active, switchTo } = useOrganizations()

  return (
    <div className="flex flex-col gap-6">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-bold tracking-tight">
            {t("Organizations")}
          </h1>
          <p className="text-muted-foreground">
            {t("Every request acts on the active organization.")}
          </p>
        </div>
        <AddOrganization />
      </div>

      <ul className="flex flex-col gap-2">
        {organizations.map((org) => (
          <li
            key={org.id}
            className="flex items-center justify-between rounded-md border p-3"
          >
            <div className="flex items-center gap-2">
              <span className="font-medium">{org.name}</span>
              {org.is_personal && (
                <Badge variant="outline">{t("Personal")}</Badge>
              )}
              <Badge variant="secondary">{roleLabel(org.role)}</Badge>
            </div>
            {org.id === active?.id ? (
              <Badge>{t("Active")}</Badge>
            ) : (
              <Button
                variant="outline"
                size="sm"
                onClick={() => switchTo(org.id)}
              >
                {t("Make active")}
              </Button>
            )}
          </li>
        ))}
      </ul>

      {active && (
        <section className="flex flex-col gap-2">
          <h2 className="text-lg font-semibold">
            {t("Members of {{name}}", { name: active.name })}
          </h2>
          {/* A new organization starts from its first page of members. */}
          <Members key={active.id} organizationId={active.id} />
        </section>
      )}
    </div>
  )
}
