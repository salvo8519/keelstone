// Keelstone: a period chosen from presets or entered as a custom value, one component for every
// screen that offers one (the expiry of a key, the overlap of a rotation, the maximum age of
// keys). The presets and the bounds come from the screen, which reads them from the API; the
// component appends the custom choice and shows its field (a date, or a number with its unit)
// only when it is chosen. Built on OptionSelect and the input of the theme.
import type { ReactNode } from "react"

import OptionSelect, { type Option } from "@/components/Common/OptionSelect"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { CUSTOM } from "@/lib/periods"

/** The custom field: a day of the calendar, or a whole number in a unit. */
export type CustomInput =
  | { kind: "date"; min?: string; max?: string }
  | { kind: "number"; min: number; max: number; unit: string }

interface PresetOrCustomProps {
  id: string
  label: string
  /** The chosen option: one of `options`, or CUSTOM. */
  value: string
  options: readonly Option[]
  onChange: (value: string) => void
  customLabel: string
  customValue: string
  onCustomChange: (value: string) => void
  input: CustomInput
  /** What the choice gives (a resulting date, the limit in force). */
  hint?: ReactNode
  /** Why the custom value is refused, shown under the field. */
  error?: string | null
  disabled?: boolean
}

export const PresetOrCustom = ({
  id,
  label,
  value,
  options,
  onChange,
  customLabel,
  customValue,
  onCustomChange,
  input,
  hint,
  error,
  disabled,
}: PresetOrCustomProps) => {
  const customId = `${id}-custom`
  const messageId = `${id}-message`
  return (
    <div className="grid gap-2">
      <Label htmlFor={id}>{label}</Label>
      <OptionSelect
        id={id}
        label={label}
        value={value}
        options={[...options, { value: CUSTOM, label: customLabel }]}
        onChange={onChange}
        disabled={disabled}
      />
      {value === CUSTOM && (
        <div className="flex items-center gap-2">
          <Input
            id={customId}
            aria-label={customLabel}
            aria-invalid={!!error}
            aria-describedby={messageId}
            type={input.kind}
            inputMode={input.kind === "number" ? "numeric" : undefined}
            min={input.min}
            max={input.max}
            step={input.kind === "number" ? 1 : undefined}
            value={customValue}
            onChange={(event) => onCustomChange(event.target.value)}
            disabled={disabled}
          />
          {input.kind === "number" && (
            <span className="text-sm text-muted-foreground">{input.unit}</span>
          )}
        </div>
      )}
      <div id={messageId}>
        {error && <p className="text-sm text-destructive">{error}</p>}
        {hint && <p className="text-sm text-muted-foreground">{hint}</p>}
      </div>
    </div>
  )
}

export default PresetOrCustom
