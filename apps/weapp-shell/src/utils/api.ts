/** The site's API for a mini program: WeChat vouches for the person, and the token stays in memory. */
import { lang, say } from './text'

declare const __API_BASE__: string
export const configured = Boolean(__API_BASE__)

/** ``code`` is the server's name for what went wrong, or 'offline'. ``sentence`` says it to the person, in their language. */
export class ApiError extends Error {
  constructor(readonly code: string, readonly sentence = '') { super(code) }
}

type Reply = { statusCode: number; data: any }
let token = ''
let signingIn: Promise<void> | null = null

function send(path: string, data?: object): Promise<Reply> {
  return new Promise((resolve, reject) => {
    wx.request({
      url: __API_BASE__ + path,
      method: data ? 'POST' : 'GET',
      data,
      header: { 'Accept-Language': lang, ...(token && { Authorization: `Bearer ${token}` }) },
      timeout: 15000,
      success: resolve as (reply: unknown) => void,
      fail: () => reject(new ApiError('offline')),
    })
  })
}

async function signIn() {
  const code = await new Promise<string>((resolve, reject) => {
    wx.login({ success: result => resolve(result.code), fail: () => reject(new ApiError('offline')) })
  })
  const { statusCode, data } = await send('/api/v1/auth/wechat', { code })
  if (statusCode !== 200 || !data?.access_token) throw new ApiError(data?.error ?? 'other')
  token = data.access_token
}

/** Ask the site, signing in first when needed. A token lasts an hour; when it has run out, sign in once more. */
export async function ask(path: string, data?: object): Promise<any> {
  for (let attempt = 0; ; attempt++) {
    if (!token) {
      signingIn ??= signIn().finally(() => { signingIn = null })
      await signingIn
    }
    const used = token
    const reply = await send(path, data)
    if (reply.statusCode >= 200 && reply.statusCode < 300) return reply.data
    if (reply.statusCode !== 401 || attempt) {
      // 422 is a change the trip did not take, and the server has written out why; other details are for developers.
      throw new ApiError(reply.data?.error ?? 'other', reply.statusCode === 422 ? String(reply.data?.detail ?? '') : '')
    }
    if (token === used) token = ''
  }
}

/** What to tell the person. */
export function explain(error: unknown): string {
  if (!(error instanceof ApiError)) return say('error.other')
  return say(`error.${error.code}`) || error.sentence || say('error.other')
}
