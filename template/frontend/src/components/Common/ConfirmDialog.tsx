// Keelstone: a confirmation before a change that applies to a whole organization, one pattern
// for every screen. Controlled by the screen (open, onOpenChange); the confirm button shows the
// pending state of the change.
import type { ReactNode } from "react"

import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { LoadingButton } from "@/components/ui/loading-button"
import { t } from "@/i18n"

interface ConfirmDialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  title: string
  description: ReactNode
  confirmLabel: string
  onConfirm: () => void
  loading?: boolean
  variant?: "default" | "destructive"
}

const ConfirmDialog = ({
  open,
  onOpenChange,
  title,
  description,
  confirmLabel,
  onConfirm,
  loading = false,
  variant = "default",
}: ConfirmDialogProps) => (
  <Dialog open={open} onOpenChange={onOpenChange}>
    <DialogContent className="sm:max-w-md">
      <DialogHeader>
        <DialogTitle>{title}</DialogTitle>
        <DialogDescription>{description}</DialogDescription>
      </DialogHeader>
      <DialogFooter>
        <DialogClose asChild>
          <Button variant="outline" disabled={loading}>
            {t("Cancel")}
          </Button>
        </DialogClose>
        <LoadingButton loading={loading} variant={variant} onClick={onConfirm}>
          {confirmLabel}
        </LoadingButton>
      </DialogFooter>
    </DialogContent>
  </Dialog>
)

export default ConfirmDialog
