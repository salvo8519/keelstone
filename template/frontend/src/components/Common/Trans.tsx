// Keelstone: a translated sentence with React elements in it. The project uses i18next without
// react-i18next: each element is interpolated as a marker and put back in its place, so the
// translation decides where it goes.
import { Fragment, type ReactNode } from "react"

import { t } from "@/i18n"
import { plainValues, slotMarker, splitSlots } from "@/lib/slots"

interface TransProps {
  /** The English text, the key of the translation, with {{name}} placeholders. */
  text: string
  /** Placeholders replaced by plain values. */
  values?: Record<string, string | number>
  /** Placeholders replaced by elements. */
  elements: Record<string, ReactNode>
}

export function Trans({ text, values, elements }: TransProps) {
  const markers = Object.fromEntries(
    Object.keys(elements).map((name) => [name, slotMarker(name)]),
  )
  const parts = splitSlots(t(text, { ...plainValues(values), ...markers }))
  return (
    <>
      {parts.map((part) => (
        <Fragment key={part.key}>
          {"slot" in part ? elements[part.slot] : part.text}
        </Fragment>
      ))}
    </>
  )
}
