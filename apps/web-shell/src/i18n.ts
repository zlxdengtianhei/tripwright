import { createContext, useContext } from 'react'

export type Lang = 'zh' | 'en'

export interface LangContextValue {
  lang: Lang
  setLang: (lang: Lang) => void
  /** Inline bilingual literal: t('预算', 'Budget'). */
  t: (zh: string, en: string) => string
}

const COOKIE = 'tw_lang'

function supported(tag: string | null | undefined): Lang | null {
  const primary = (tag ?? '').trim().toLowerCase().split('-')[0]
  return primary === 'zh' || primary === 'en' ? primary : null
}

/** Same order as the server's platform/locale.py: address, saved choice, browser, English. */
export function detectLang(): Lang {
  const saved = document.cookie.match(new RegExp(`(?:^|; )${COOKIE}=([^;]*)`))?.[1]
  return supported(new URLSearchParams(window.location.search).get('lang'))
    ?? supported(saved)
    ?? (navigator.languages ?? [navigator.language]).map(supported).find(Boolean)
    ?? 'en'
}

/** Keep the choice for every page of the site, and drop ?lang= so a reload does not undo it. */
export function saveLang(lang: Lang) {
  const secure = window.location.protocol === 'https:' ? '; Secure' : ''
  document.cookie = `${COOKIE}=${lang}; Max-Age=31536000; Path=/; SameSite=Lax${secure}`
  const url = new URL(window.location.href)
  if (url.searchParams.has('lang')) {
    url.searchParams.delete('lang')
    window.history.replaceState(null, '', url)
  }
}

export const LangContext = createContext<LangContextValue>({
  lang: 'en',
  setLang: () => undefined,
  t: (_zh, en) => en,
})

export const useLang = (): LangContextValue => useContext(LangContext)

/** Pick a string from a bilingual {zh, en} object (or pass through plain strings). */
export function pickBi(value: unknown, lang: Lang): string {
  if (value === null || value === undefined) return ''
  if (typeof value === 'string') return value
  if (typeof value === 'object') {
    const obj = value as Record<string, unknown>
    const zh = typeof obj.zh === 'string' ? obj.zh : ''
    const en = typeof obj.en === 'string' ? obj.en : ''
    return (lang === 'zh' ? zh || en : en || zh) || ''
  }
  return String(value)
}
