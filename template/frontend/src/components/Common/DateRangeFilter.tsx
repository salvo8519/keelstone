// Keelstone: a period of days chosen by its first and last day, both included. An empty bound is
// left to the API, which answers with the period it used: the screen shows that one.
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { t } from "@/i18n"

/** Days as ISO dates (YYYY-MM-DD); undefined lets the API choose. */
export interface DateRange {
  start?: string
  end?: string
}

interface DateRangeFilterProps {
  value: DateRange
  onChange: (value: DateRange) => void
}

export const DateRangeFilter = ({ value, onChange }: DateRangeFilterProps) => (
  <div className="flex flex-wrap items-end gap-4">
    <div className="flex flex-col gap-2">
      <Label htmlFor="range-start">{t("From")}</Label>
      <Input
        id="range-start"
        type="date"
        value={value.start ?? ""}
        max={value.end}
        onChange={(event) =>
          onChange({ ...value, start: event.target.value || undefined })
        }
      />
    </div>
    <div className="flex flex-col gap-2">
      <Label htmlFor="range-end">{t("To")}</Label>
      <Input
        id="range-end"
        type="date"
        value={value.end ?? ""}
        min={value.start}
        onChange={(event) =>
          onChange({ ...value, end: event.target.value || undefined })
        }
      />
    </div>
  </div>
)
