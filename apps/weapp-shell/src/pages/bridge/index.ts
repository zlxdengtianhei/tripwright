import { contextText, tripId } from '../../utils/trip'

const apiBase = getApp().globalData.apiBase

function postImport(
  page: { setData: (update: Record<string, unknown>) => void },
  token: string,
  text: string,
) {
  wx.request<{ status?: string; error?: string; import_id?: string }>({
    url: `${apiBase}/api/v1/copy-bridge/${encodeURIComponent(tripId)}/import`,
    method: 'POST',
    header: { Authorization: `Bearer ${token}` },
    data: { raw_text: text },
    timeout: 10000,
    success: ({ statusCode, data }) => {
      if (data?.status === 'blocked_privacy' || data?.error === 'privacy_blocked') {
        page.setData({ message: '内容含敏感信息，请删除后重试。' })
      } else if (statusCode >= 200 && statusCode < 300 && data?.status === 'pending_review') {
        page.setData({ reply: '', message: '已进入待审队列。审核前不会更改行程。' })
      } else if (statusCode === 401) {
        getApp().globalData.authToken = ''
        page.setData({ message: '会话已过期，请重新点击提交。' })
      } else {
        page.setData({ message: '未收到待审确认，请核对内容和服务状态。' })
      }
    },
    fail: () => page.setData({ message: '连接失败，已保留原文。请检查网络后重试。' }),
    complete: () => page.setData({ busy: false }),
  })
}

Page({
  data: { reply: '', busy: false, message: '', copied: '', configured: Boolean(apiBase) },
  copyTrip() {
    wx.setClipboardData({
      data: contextText(),
      success: () => this.setData({ copied: '已复制。请切换到外部应用粘贴。' }),
      fail: () => this.setData({ copied: '复制失败，请检查剪贴板权限后重试。' }),
    })
  },
  onReply(event: { detail: { value: string } }) {
    this.setData({ reply: event.detail.value, message: '' })
  },
  submit() {
    const text = this.data.reply.trim()
    if (this.data.busy || !text || !apiBase) return
    this.setData({ busy: true, message: '' })
    const gd = getApp().globalData as { apiBase: string; authToken?: string }
    if (gd.authToken) {
      postImport(this, gd.authToken, text)
      return
    }
    wx.request<{ access_token?: string }>({
      url: `${apiBase}/api/v1/auth/anonymous`,
      method: 'POST',
      data: { display_name: 'WeApp Guest' },
      timeout: 10000,
      success: ({ statusCode, data }) => {
        if (statusCode >= 200 && statusCode < 300 && data?.access_token) {
          gd.authToken = data.access_token
          postImport(this, data.access_token, text)
        } else {
          this.setData({ busy: false, message: '无法建立访客会话，请检查服务状态后重试。' })
        }
      },
      fail: () => this.setData({ busy: false, message: '连接失败，已保留原文。请检查网络后重试。' }),
    })
  },
})
