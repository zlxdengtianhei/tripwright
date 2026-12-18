import { budget, defaults, dayOverrides, selection, select, specs } from '../../utils/trip'

type Change = { currentTarget: { dataset: { key: string } }, detail: { value: number | string } }

Page({
  data: budget(),
  changeSlider(event: Change) {
    const { key } = event.currentTarget.dataset
    const spec = specs.find(s => s.key === key)
    const value = Number(event.detail.value)
    if (!spec || !Number.isInteger(value) || value < spec.min || value > spec.max) return
    select({ ...selection, [key]: value })
    this.setData(budget())
  },
  changeDay(event: Change) {
    const { key } = event.currentTarget.dataset
    const day = dayOverrides.find(d => d.controlKey === key)
    const choice = day?.options[Number(event.detail.value)]
    if (!choice) return
    select({ ...selection, [key]: choice.id })
    this.setData(budget())
  },
  reset() {
    select({ ...defaults })
    this.setData(budget())
  },
})
