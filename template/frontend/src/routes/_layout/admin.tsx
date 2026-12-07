import { keepPreviousData, useQuery } from "@tanstack/react-query"
import { createFileRoute, redirect } from "@tanstack/react-router"
import { useEffect, useState } from "react"
import { BRAND_NAME } from "@/brand"
import { type UserRead, UsersService } from "@/client"
import AddUser from "@/components/Admin/AddUser"
import { columns, type UserTableData } from "@/components/Admin/columns"
import { DataTable } from "@/components/Common/DataTable"
import PendingUsers from "@/components/Pending/PendingUsers"
import useAuth from "@/hooks/useAuth"
import { t } from "@/i18n"
import { firstPage, type PageQuery, pageQuery } from "@/lib/pagination"
import { isAdmin } from "@/lib/session"

// Keelstone: the list is the platform's: its answer does not depend on the organization, so its
// key has none (queries whose answer depends on it use tenantQueryOptions, src/lib/session.ts).
// Keelstone: one page of users at a time, paged by the API. Upstream read the first 100 users
// and paged them in the browser, so the others were never listed, with no notice.
function getUsersQueryOptions(query: PageQuery) {
  return {
    queryFn: async () => (await UsersService.readUsers({ query })).data,
    queryKey: ["users", query],
  }
}

export const Route = createFileRoute("/_layout/admin")({
  component: Admin,
  beforeLoad: async () => {
    const { data: user } = await UsersService.readCurrentUser()
    if (!isAdmin(user)) {
      throw redirect({
        to: "/",
      })
    }
  },
  head: () => ({
    meta: [
      {
        title: `${t("Admin")} - ${BRAND_NAME}`,
      },
    ],
  }),
})

function UsersTable() {
  const { user: currentUser } = useAuth()
  const [pagination, setPagination] = useState(firstPage)
  const { data: users, isPlaceholderData } = useQuery({
    ...getUsersQueryOptions(pageQuery(pagination)),
    // The page shown stays until the next one arrives, instead of a blank table.
    placeholderData: keepPreviousData,
    // As useSuspenseQuery, which it replaces: a failure with nothing to show reaches the error
    // page of the route; a failed refetch keeps the page shown.
    throwOnError: (_error, query) => query.state.data === undefined,
  })

  // A page past the end, after users were deleted: show the last page instead.
  const pages = users?.pages ?? 0
  useEffect(() => {
    if (pages > 0 && pagination.pageIndex >= pages)
      setPagination((current) => ({ ...current, pageIndex: pages - 1 }))
  }, [pages, pagination.pageIndex])

  if (!users) return <PendingUsers />

  const tableData: UserTableData[] = users.items.map((user: UserRead) => ({
    ...user,
    isCurrentUser: currentUser?.id === user.id,
  }))

  return (
    <DataTable
      columns={columns}
      data={tableData}
      serverPagination={{
        pagination,
        onPaginationChange: setPagination,
        rowCount: users.total,
        loading: isPlaceholderData,
      }}
    />
  )
}

function Admin() {
  return (
    <div className="flex flex-col gap-6">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-bold tracking-tight">{t("Users")}</h1>
          <p className="text-muted-foreground">
            {t("Manage user accounts and permissions")}
          </p>
        </div>
        <AddUser />
      </div>
      <UsersTable />
    </div>
  )
}
