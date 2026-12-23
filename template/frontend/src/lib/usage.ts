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
