import { createContext, useContext } from 'react'

export type Lang = 'zh' | 'en'

export interface LangContextValue {
  lang: Lang
  setLang: (lang: Lang) => void
  /** Inline bilingual literal: t('预算', 'Budget'). */
  t: (zh: string, en: string) => string
}

export const LangContext = createContext<LangContextValue>({
  lang: 'zh',
  setLang: () => undefined,
  t: (zh) => zh,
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
