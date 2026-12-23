// Keelstone: numbers shown in the language of the interface, one rule for every screen.
import { currentLanguage } from "@/i18n"

export const formatCount = (value: number): string =>
  new Intl.NumberFormat(currentLanguage()).format(value)
