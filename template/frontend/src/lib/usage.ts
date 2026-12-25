// Keelstone (block B): who a row of an organization's usage belongs to. The API gives a name and
// an address for members of the organization only (decision record 0001): a former member is
// known by identifier, an API key by its name. No imports from the interface, so that the unit
// tests run without it; the screen translates the kind (components/Usage/columns.tsx).
import { boundedInteger, CUSTOM, NONE } from "@/lib/periods"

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

// Keelstone (block B, #69): one limit of an organization (its monthly budget or its turns per
// person per day) as the form of the Usage screen holds it: the platform default (NONE) or a
// custom number, as typed. A value stored above a platform cap lowered later is held to the cap:
// the form starts from the cap and says so, so that saving it (or the other limit) succeeds.
export interface LimitDraft {
  choice: string
  custom: string
}

export function limitDraft(
  stored: number | null | undefined,
  cap: number,
): { draft: LimitDraft; heldToCap: boolean } {
  if (!stored) return { draft: { choice: NONE, custom: "" }, heldToCap: false }
  const heldToCap = stored > cap
  return {
    draft: { choice: CUSTOM, custom: String(heldToCap ? cap : stored) },
    heldToCap,
  }
}

/** The value a draft sends: null for the default, the number, or undefined when it is refused. */
export function limitValue(
  draft: LimitDraft,
  min: number,
  max: number,
): number | null | undefined {
  if (draft.choice === NONE) return null
  return boundedInteger(draft.custom, min, max) ?? undefined
}
