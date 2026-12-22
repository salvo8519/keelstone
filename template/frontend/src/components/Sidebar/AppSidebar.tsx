import { BarChart3, Building2, Home, KeyRound, Users } from "lucide-react"

import { SidebarAppearance } from "@/components/Common/Appearance"
import { LanguageSwitcher } from "@/components/Common/LanguageSwitcher"
import { Logo } from "@/components/Common/Logo"
import { OrganizationSwitcher } from "@/components/Organizations/OrganizationSwitcher"
import {
  Sidebar,
  SidebarContent,
  SidebarFooter,
  SidebarHeader,
} from "@/components/ui/sidebar"
import useAuth from "@/hooks/useAuth"
import useOrganizations from "@/hooks/useOrganizations"
import { t } from "@/i18n"
import { administersOrganization } from "@/lib/organizations"
import { isAdmin } from "@/lib/session"
import { type Item, Main } from "./Main"
import { User } from "./User"

const baseItems: Item[] = [
  { icon: Home, title: t("Dashboard"), path: "/" },
  { icon: Building2, title: t("Organizations"), path: "/organizations" },
  { icon: KeyRound, title: t("API keys"), path: "/api-keys" },
]

// Keelstone (block B): the usage of the active organization, for its owners and administrators.
const usageItem: Item = { icon: BarChart3, title: t("Usage"), path: "/usage" }

export function AppSidebar() {
  const { user: currentUser } = useAuth()
  const { active } = useOrganizations()

  const items = [
    ...baseItems,
    ...(administersOrganization(active?.role) ? [usageItem] : []),
    ...(isAdmin(currentUser)
      ? [{ icon: Users, title: t("Admin"), path: "/admin" }]
      : []),
  ]

  return (
    <Sidebar collapsible="icon">
      <SidebarHeader className="px-4 py-6 group-data-[collapsible=icon]:px-0 group-data-[collapsible=icon]:items-center">
        <Logo variant="responsive" />
      </SidebarHeader>
      <SidebarContent>
        <OrganizationSwitcher />
        <Main items={items} />
      </SidebarContent>
      <SidebarFooter>
        <LanguageSwitcher />
        <SidebarAppearance />
        <User user={currentUser} />
        <p
          className="px-2 text-xs text-muted-foreground group-data-[collapsible=icon]:hidden"
          data-testid="app-version"
        >
          {t("Version {{version}}", { version: __APP_VERSION__ })}
        </p>
      </SidebarFooter>
    </Sidebar>
  )
}

export default AppSidebar
