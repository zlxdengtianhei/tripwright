/** A plan as the pages show it: each day with its lines in time order. */
import { dayLabel } from './text'

export type Line = { key: string; time: string; what: string; note: string }
export type Day = { date: string; label: string; title: string; lines: Line[] }

const joined = (parts: unknown[]) => [...new Set(parts.filter(Boolean).map(String))].join(' · ')

export function daysOf(plan: any): Day[] {
  const names: Record<string, string> = {}
  for (const place of plan?.places ?? []) names[place.id] = place.name || place.name_local
  return (plan?.days ?? []).map((day: any): Day => {
    // The first plan is the current one; the others are alternatives nobody has chosen.
    const blocks = (day.plans?.[0]?.tracks ?? []).flatMap((track: any) => track.blocks ?? [])
    const lines = [...(day.anchors ?? []).map((entry: any) => ({ ...entry, start: entry.time })), ...blocks]
    return {
      date: day.date, label: dayLabel(day.date), title: day.title && day.title !== day.date ? day.title : '',
      lines: lines
        .map((entry: any, index: number): Line => ({
          key: String(entry.id ?? index), time: entry.start ?? '', note: entry.note ?? '',
          what: joined([names[entry.place], entry.text]) || (entry.options ?? []).map((id: string) => names[id]).filter(Boolean).join(' / '),
        }))
        .sort((a, b) => (a.time < b.time ? -1 : a.time > b.time ? 1 : 0)),
    }
  })
}
