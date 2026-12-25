// Keelstone (block B): the token usage of the active organization, for its owners and
// administrators: the totals of a period and their breakdown per day and model, per person or
// API key, and per conversation. Usage is counted for the organization (decision record 0001).
// With its monthly token budget and agent turns per person per day (block B, #69).
import { useQuery } from "@tanstack/react-query"
import { createFileRoute } from "@tanstack/react-router"
import { useState } from "react"

import { UsageService } from "@/client"
import {
  type DateRange,
  DateRangeFilter,
} from "@/components/Common/DateRangeFilter"
import { ServerDataTable } from "@/components/Common/ServerDataTable"
import { StatCard } from "@/components/Common/StatCard"
import {
  conversationColumns,
  dayColumns,
  userColumns,
} from "@/components/Usage/columns"
import { UsageLimits } from "@/components/Usage/UsageLimits"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { useActiveOrganizationId } from "@/hooks/useOrganizations"
import { t } from "@/i18n"
import { formatCount } from "@/lib/numbers"
import type { OffsetQuery } from "@/lib/pagination"
import {
  onOrganization,
  tenantQueryKey,
  tenantQueryOptions,
} from "@/lib/session"

export const Route = createFileRoute("/_layout/usage")({
  component: Usage,
  head: () => ({ meta: [{ title: t("Usage") }] }),
})

const usageKey = ["usage"] as const

// Keelstone: the page belongs to one organization; a switch mounts it again (key) with the
// period chosen by the API.
function Usage() {
  const organizationId = useActiveOrganizationId()
  return (
    <OrganizationUsage
      key={organizationId ?? "personal"}
      organizationId={organizationId}
    />
  )
}

function OrganizationUsage({
  organizationId,
}: {
  organizationId: string | null
}) {
  const [range, setRange] = useState<DateRange>({})
  const period = { start: range.start, end: range.end }
  const { data: summary, error } = useQuery(
    tenantQueryOptions(
      [...usageKey, "summary", period],
      organizationId,
      async (options) =>
        (await UsageService.readUsageSummary({ ...options, query: period }))
          .data,
    ),
  )
  // Each breakdown asks for the period the summary used, so all of them show the same days.
  const shown = summary ? { start: summary.start, end: summary.end } : period
  const breakdown = (name: string) =>
    tenantQueryKey([...usageKey, name, shown], organizationId)
  const page = (query: OffsetQuery) => ({
    ...onOrganization(organizationId),
    query: { ...shown, ...query },
  })

  return (
    <div className="flex flex-col gap-6">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold tracking-tight">{t("Usage")}</h1>
          <p className="text-muted-foreground">
            {t(
              "Model tokens used in the active organization, by day, by person and by conversation.",
            )}
          </p>
        </div>
        <DateRangeFilter value={{ ...shown, ...range }} onChange={setRange} />
      </div>
      {error ? (
        <p className="text-muted-foreground">
          {t(
            "Only owners and administrators of the organization read its usage.",
          )}
        </p>
      ) : (
        <>
          <UsageLimits organizationId={organizationId} />
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-5">
            <StatCard
              label={t("Calls")}
              value={summary ? formatCount(summary.calls) : "-"}
            />
            <StatCard
              label={t("Input tokens")}
              value={summary ? formatCount(summary.input_tokens) : "-"}
            />
            <StatCard
              label={t("Output tokens")}
              value={summary ? formatCount(summary.output_tokens) : "-"}
            />
            <StatCard
              label={t("Cached tokens")}
              value={summary ? formatCount(summary.cached_tokens) : "-"}
              note={t("Part of the input tokens")}
            />
            <StatCard
              label={t("Estimated calls")}
              value={summary ? formatCount(summary.estimated_calls) : "-"}
              note={t("Tokens estimated: the provider reported no counts")}
            />
          </div>
          {summary && (
            <Tabs defaultValue="days">
              <TabsList>
                <TabsTrigger value="days">{t("By day and model")}</TabsTrigger>
                <TabsTrigger value="users">{t("By person")}</TabsTrigger>
                <TabsTrigger value="conversations">
                  {t("By conversation")}
                </TabsTrigger>
              </TabsList>
              <TabsContent value="days">
                <ServerDataTable
                  key={JSON.stringify(shown)}
                  columns={dayColumns()}
                  queryKey={breakdown("days")}
                  fetchPage={async (query) =>
                    (await UsageService.listUsageByDay(page(query))).data
                  }
                />
              </TabsContent>
              <TabsContent value="users">
                <ServerDataTable
                  key={JSON.stringify(shown)}
                  columns={userColumns()}
                  queryKey={breakdown("users")}
                  fetchPage={async (query) =>
                    (await UsageService.listUsageByUser(page(query))).data
                  }
                />
              </TabsContent>
              <TabsContent value="conversations">
                <ServerDataTable
                  key={JSON.stringify(shown)}
                  columns={conversationColumns()}
                  queryKey={breakdown("conversations")}
                  fetchPage={async (query) =>
                    (await UsageService.listUsageByConversation(page(query)))
                      .data
                  }
                />
              </TabsContent>
            </Tabs>
          )}
        </>
      )}
    </div>
  )
}
