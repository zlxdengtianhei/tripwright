import { ask, configured, explain } from '../../utils/api'
import { dayLabel, say, words } from '../../utils/text'

type Trip = { trip_id: string; title: string; start?: string; end?: string }

Page({
  data: {
    t: words('trips.title', 'trips.empty', 'trips.link', 'trips.link.why', 'loading', 'retry'),
    trips: [] as { id: string; title: string; when: string }[],
    state: 'loading', message: '',
  },
  /** Every time the page comes back into view: a trip may have been changed, or an account connected. */
  onShow() {
    wx.setNavigationBarTitle({ title: 'TripWright' })
    void this.load()
  },
  async load() {
    if (!configured) return this.setData({ state: 'failed', message: say('trips.setup') })
    try {
      const { trips } = await ask('/api/v1/trips') as { trips: Trip[] }
      this.setData({
        state: 'ready', message: '',
        trips: trips.map(({ trip_id, title, start, end }) => ({
          id: trip_id, title, when: start && end ? `${dayLabel(start)} – ${dayLabel(end)}` : '',
        })),
      })
    } catch (error) {
      this.setData({ state: 'failed', message: explain(error) })
    }
  },
  retry() {
    this.setData({ state: 'loading' })
    void this.load()
  },
})
