import { ask, explain } from '../../utils/api'
import { daysOf, type Day } from '../../utils/plan'
import { say, words } from '../../utils/text'

type Typed = { detail: { value: string } }

Page({
  data: {
    t: words('trip.days', 'trip.empty', 'trip.wants', 'trip.wants.none', 'trip.checks', 'trip.change', 'trip.kind.plan', 'trip.kind.want',
      'trip.day', 'trip.time', 'trip.save', 'trip.bridge', 'loading', 'retry'),
    id: '', state: 'loading', message: '', title: '', version: '',
    days: [] as Day[], wants: [] as string[], checks: [] as string[],
    kind: 'plan', hint: say('trip.say.plan'), day: 0, time: '14:00', text: '', busy: false, note: '', failed: false,
  },
  onLoad({ id = '' }: { id?: string }) {
    this.setData({ id })
    void this.load()
  },
  show(detail: any) {
    const days = daysOf(detail.plan)
    // A trip may hold requests before it has a plan; then there is no day to add to.
    if (!days.length) this.setData({ kind: 'want', hint: say('trip.say.want') })
    wx.setNavigationBarTitle({ title: detail.title })
    this.setData({
      state: 'ready', title: detail.title, version: say('trip.version', { n: detail.version }), days,
      wants: detail.items.map((item: any) => item.text), checks: detail.pending_checks.map((check: any) => check.question ?? check.text),
    })
  },
  async load() {
    try {
      this.show(await ask(`/api/v1/trips/${encodeURIComponent(this.data.id)}`))
    } catch (error) {
      this.setData({ state: 'failed', message: explain(error) })
    }
  },
  retry() {
    this.setData({ state: 'loading' })
    void this.load()
  },
  choose({ currentTarget }: { currentTarget: { dataset: { kind: string } } }) {
    const { kind } = currentTarget.dataset
    this.setData({ kind, hint: say(`trip.say.${kind}`), note: '' })
  },
  onDay({ detail }: Typed) { this.setData({ day: Number(detail.value) }) },
  onTime({ detail }: Typed) { this.setData({ time: detail.value }) },
  onText({ detail }: Typed) { this.setData({ text: detail.value, note: '' }) },
  /** The sentence is stored as written. No model reads it, here or on the server. */
  async save() {
    const { id, kind, days, day, time, busy } = this.data
    const text = this.data.text.trim()
    if (busy || !text) return
    this.setData({ busy: true, note: '' })
    try {
      const change = kind === 'want' ? { add_requirement: text } : { add_block_text: text, day_date: days[day].date, block_start: time }
      const detail = await ask(`/api/v1/trips/${encodeURIComponent(id)}/ai-edit`, change)
      this.show(detail)
      this.setData({ text: '', note: say('trip.saved', { n: detail.version }), failed: false })
    } catch (error) {
      this.setData({ note: explain(error), failed: true })
    }
    this.setData({ busy: false })
  },
})
