import { budgetCanvas, bridgeTripContext as trip } from '../../../web-shell/src/fixtures'
import { evaluateCanvas, fmtCents } from './evaluator'

export const { defaults, specs, dayOverrides } = budgetCanvas.state.controls
export const tripId = trip.trip_id

// Tab pages share only the current demo selection. Pasted replies stay on the bridge page.
export let selection: Record<string, string | number> = { ...defaults }

export function select(next: typeof selection) {
  selection = next
}

export function budget() {
  const { results, errors } = evaluateCanvas(budgetCanvas, selection)
  if (Object.keys(errors).length) throw new Error(Object.values(errors).join(', '))
  const days = dayOverrides.map(({ day, controlKey, options, defaultOption }) => {
    const index = options.findIndex(opt => opt.id === selection[controlKey])
    const choice = options[index]
    return {
      day: day.slice(5), key: controlKey, index,
      choices: options.map(o => o.label.zh),
      label: choice.label.zh, price: fmtCents(choice.amountMinor),
      changed: choice.id !== defaultOption,
    }
  })
  return {
    days,
    sliders: specs.map(({ key, label, min, max, unit }) => ({
      key, label: label.zh, min, max, unit: unit.zh, value: selection[key],
    })),
    changed: Object.entries(defaults).some(([k, v]) => selection[k] !== v),
    total: fmtCents(results.flex_daily_total),
    combo: fmtCents(results.stuhleck_combo_total),
    lunch: fmtCents(results.lunch_est),
    rental: fmtCents(results.rental_cost),
    stay: fmtCents(results.stay_cost),
  }
}

export function contextText() {
  const { days, total } = budget()
  const context = {
    trip_id: tripId, title: trip.title, dates: trip.dates,
    people: selection.people, rental_days: selection.rental_days, nights: selection.nights,
    days: [trip.days[0], ...days.map(d => d.day + ' ' + d.label), trip.days[4]],
    estimated_total: total, preferences: trip.constraints.slice(0, 3), check: trip.open_questions,
  }
  return [
    '以下是虚构行程。请检查换乘和活动安排，列出待核事项，不要编造票价。',
    JSON.stringify(context),
    '请按以下格式返回，保留首尾标记。',
    '---TRIPWRIGHT-REPLY-BEGIN---',
    JSON.stringify({ trip_id: tripId, summary: '简要建议', todos: ['待核事项'] }),
    '---TRIPWRIGHT-REPLY-END---',
  ].join('\n')
}
