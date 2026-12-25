// Keelstone (block B): who a row of an organization's usage belongs to. The API gives a name and
// an address for members of the organization only (decision record 0001): a former member is
// known by identifier, an API key by its name. No imports from the interface, so that the unit
// tests run without it; the screen translates the kind (components/Usage/columns.tsx).

interface UsageAuthor {
  user_id?: string | null
  full_name?: string | null
  email?: string | null
  api_key_id?: string | null
  api_key_name?: string | null
}

export type UsagePrincipal =
  | { kind: "member"; label: string }
  | { kind: "former_member"; id: string }
  | { kind: "api_key"; label: string }
  | { kind: "deleted" }

export function usagePrincipal(row: UsageAuthor): UsagePrincipal {
  if (row.email)
    return {
      kind: "member",
      label: row.full_name ? `${row.full_name} (${row.email})` : row.email,
    }
  if (row.user_id) return { kind: "former_member", id: row.user_id }
  if (row.api_key_id)
    return { kind: "api_key", label: row.api_key_name ?? row.api_key_id }
  return { kind: "deleted" }
}

// Keelstone (block B, #69): the state of the monthly token budget a screen shows, from the
// highest warning threshold the API reports (GET /usage/limits): the last threshold refuses new
// agent turns.
export type BudgetState = "within" | "warning" | "exhausted"

interface BudgetReading {
  threshold_reached?: number | null
  warning_thresholds: number[]
}

export function budgetState(limits: BudgetReading): BudgetState {
  const reached = limits.threshold_reached
  if (reached === null || reached === undefined) return "within"
  return reached >= Math.max(...limits.warning_thresholds)
    ? "exhausted"
    : "warning"
}
