// Keelstone: the API keys a member created that still authenticate, with the action that revokes
// each. Keys belong to the organization and stay active when their creator's access is
// suspended: the owner or administrator decides on each one here.
import type { ApiKeyRead } from "@/client"
import RevokeApiKey from "@/components/ApiKeys/RevokeApiKey"
import { t } from "@/i18n"

interface MemberApiKeysProps {
  organizationId: string
  keys: ApiKeyRead[]
}

export const MemberApiKeys = ({ organizationId, keys }: MemberApiKeysProps) =>
  keys.length === 0 ? (
    <span className="text-muted-foreground">{t("None")}</span>
  ) : (
    <ul className="flex flex-col gap-2">
      {keys.map((key) => (
        <li key={key.id} className="flex items-center gap-2">
          <span className="font-mono">{key.prefix}</span>
          <span className="text-muted-foreground">{key.name}</span>
          <RevokeApiKey organizationId={organizationId} keyId={key.id} />
        </li>
      ))}
    </ul>
  )
