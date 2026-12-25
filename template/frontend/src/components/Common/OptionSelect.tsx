// Keelstone: a choice among a few options, one component for every screen that offers one (the
// overlap of a rotation, the maximum age of keys). Built on the select of the theme.
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"

export interface Option {
  value: string
  label: string
}

interface OptionSelectProps {
  value: string
  options: readonly Option[]
  onChange: (value: string) => void
  /** The name of the choice, read by assistive technologies. */
  label: string
  id?: string
  disabled?: boolean
}

export const OptionSelect = ({
  value,
  options,
  onChange,
  label,
  id,
  disabled,
}: OptionSelectProps) => (
  <Select value={value} onValueChange={onChange} disabled={disabled}>
    <SelectTrigger id={id} className="w-full" aria-label={label}>
      <SelectValue />
    </SelectTrigger>
    <SelectContent>
      {options.map((option) => (
        <SelectItem key={option.value} value={option.value}>
          {option.label}
        </SelectItem>
      ))}
    </SelectContent>
  </Select>
)

export default OptionSelect
