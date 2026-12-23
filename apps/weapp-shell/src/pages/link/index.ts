import { ask, explain } from '../../utils/api'
import { say, words } from '../../utils/text'

/** This side of joining two accounts. The website still asks its owner, so nothing here is final. */
Page({
  data: {
    t: words('link.title', 'link.how', 'link.code', 'link.go', 'link.care', 'link.agree', 'link.done'),
    step: 'enter', code: '', about: '', message: '', busy: false,
  },
  onLoad() { wx.setNavigationBarTitle({ title: say('link.title') }) },
  onCode({ detail }: { detail: { value: string } }) { this.setData({ code: detail.value, message: '' }) },
  look() { return this.claim(false) },
  agree() { return this.claim(true) },
  async claim(agree: boolean) {
    const code = this.data.code.trim()
    if (this.data.busy || !code) return
    this.setData({ busy: true, message: '' })
    try {
      const { account } = await ask('/api/v1/auth/link-claim', { code, agree })
      this.setData(agree ? { step: 'waiting', about: say('link.waiting', { name: account }) } : { step: 'offer', about: say('link.whose', { name: account }) })
    } catch (error) {
      this.setData({ step: 'enter', message: explain(error) })
    }
    this.setData({ busy: false })
  },
  done() { wx.navigateBack() },
})
