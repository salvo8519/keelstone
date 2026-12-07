// Keelstone: the token of a new or rotated key, shown once.
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { useCopyToClipboard } from "@/hooks/useCopyToClipboard"
import { t } from "@/i18n"

interface ShowTokenProps {
  token: string | null
  /** The organization the key acts on, named because it may no longer be the active one. */
  organizationName?: string
  onClose: () => void
}

export function ShowToken({
  token,
  organizationName,
  onClose,
}: ShowTokenProps) {
  const [copied, copy] = useCopyToClipboard()
  return (
    <Dialog open={token !== null} onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>{t("Store this key now")}</DialogTitle>
          <DialogDescription>
            {t(
              "This is the only time the key is shown. Send it in the X-API-Key header.",
            )}
            {organizationName &&
              ` ${t("The key acts on {{name}}.", { name: organizationName })}`}
          </DialogDescription>
        </DialogHeader>
        <code
          className="break-all rounded-md bg-muted p-3 text-sm"
          data-testid="api-key-token"
        >
          {token}
        </code>
        <DialogFooter>
          <Button variant="outline" onClick={() => token && copy(token)}>
            {copied ? t("Copied") : t("Copy")}
          </Button>
          <Button onClick={onClose}>{t("Done")}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

export default ShowToken
