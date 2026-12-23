import { ask, explain } from '../../utils/api'
import { lang, say, words } from '../../utils/text'

/** For AI apps that cannot connect to TripWright: carry the trip there, and the answer back. */
Page({
  data: {
    t: words('bridge.title', 'bridge.copy', 'bridge.copy.how', 'bridge.copy.go', 'bridge.paste', 'bridge.paste.eg', 'bridge.paste.go'),
    id: '', reply: '', busy: false, copied: '', copyFailed: false, message: '', failed: false,
  },
  onLoad({ id = '' }: { id?: string }) {
    wx.setNavigationBarTitle({ title: say('bridge.title') })
    this.setData({ id })
  },
  async copyTrip() {
    try {
      const { prompt_text } = await ask(`/api/v1/copy-bridge/${encodeURIComponent(this.data.id)}/export`, { lang })
      await wx.setClipboardData({ data: prompt_text })
      this.setData({ copied: say('bridge.copied'), copyFailed: false })
    } catch (error) {
      this.setData({ copied: explain(error), copyFailed: true })
    }
  },
  onReply({ detail }: { detail: { value: string } }) { this.setData({ reply: detail.value, message: '' }) },
  async submit() {
    const text = this.data.reply.trim()
    if (this.data.busy || !text) return
    this.setData({ busy: true, message: '' })
    try {
      await ask(`/api/v1/copy-bridge/${encodeURIComponent(this.data.id)}/import`, { raw_text: text })
      this.setData({ reply: '', message: say('bridge.received'), failed: false })
    } catch (error) {
      this.setData({ message: explain(error), failed: true })
    }
    this.setData({ busy: false })
  },
})
