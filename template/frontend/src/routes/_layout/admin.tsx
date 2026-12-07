import { useSuspenseQuery } from "@tanstack/react-query"
import { createFileRoute, redirect } from "@tanstack/react-router"
import { Suspense } from "react"
import { BRAND_NAME } from "@/brand"
import { type UserRead, UsersService } from "@/client"
import AddUser from "@/components/Admin/AddUser"
import { columns, type UserTableData } from "@/components/Admin/columns"
import { DataTable } from "@/components/Common/DataTable"
import PendingUsers from "@/components/Pending/PendingUsers"
import useAuth from "@/hooks/useAuth"
import { useActiveOrganizationId } from "@/hooks/useOrganizations"
import { t } from "@/i18n"
import { isAdmin, tenantQueryKey } from "@/lib/session"

// Keelstone: the list is the platform's, not the organization's, but it is requested with the
// organization header like every other one: keyed by it, as every query sent with that header.
function getUsersQueryOptions(organizationId: string | null) {
  return {
    queryFn: async () =>
      (await UsersService.readUsers({ query: { page: 1, size: 100 } })).data,
    queryKey: tenantQueryKey(["users"], organizationId),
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

function UsersTableContent() {
  const { user: currentUser } = useAuth()
  const organizationId = useActiveOrganizationId()
  const { data: users } = useSuspenseQuery(getUsersQueryOptions(organizationId))

  const tableData: UserTableData[] = users.items.map((user: UserRead) => ({
    ...user,
    isCurrentUser: currentUser?.id === user.id,
  }))

  return <DataTable columns={columns} data={tableData} />
}

function UsersTable() {
  return (
    <Suspense fallback={<PendingUsers />}>
      <UsersTableContent />
    </Suspense>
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
