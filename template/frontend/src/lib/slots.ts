// Keelstone: a translated sentence with marked parts, for <Trans> (components/Common/Trans.tsx).
// The project uses i18next without react-i18next: a part to render as an element is
// interpolated as a marker, and the translated text is split on the markers.

const MARK = "\u0000"

/** The value interpolated for the slot `name`: a marker that splits the translated text. */
export function slotMarker(name: string): string {
  return `${MARK}${name}${MARK}`
}

/** A piece of the sentence: text, or the place of a slot. `key` is its position. */
export type Part = { key: string; text: string } | { key: string; slot: string }

/** The text between the markers, and the slots in their place, in reading order. */
export function splitSlots(text: string): Part[] {
  const parts: Part[] = []
  text.split(MARK).forEach((piece, position) => {
    const key = String(position)
    if (position % 2 === 1) parts.push({ key, slot: piece })
    else if (piece) parts.push({ key, text: piece })
  })
  return parts
}
