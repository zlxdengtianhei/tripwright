/** What the app around this page gives us. Today only Telegram gives anything: who opened the page. */
import { signInWithTelegram } from './api'

type TelegramApp = { postEvent(name: string, data: string): void }
const telegramApp = () => (window as { TelegramWebviewProxy?: TelegramApp }).TelegramWebviewProxy

/** The signed launch data Telegram puts after the # (https://core.telegram.org/bots/webapps).
 * An ordinary browser never has it. A link that carries it there would sign the visitor in as whoever made the link,
 * so it counts only inside a Telegram app, or in a frame, which the server allows to Telegram's web client alone. */
export function telegramLaunch(): string | null {
  const sent = new URLSearchParams(window.location.hash.slice(1)).getAll('tgWebAppData')
  const inside = telegramApp() !== undefined || window.parent !== window
  return inside && sent.length === 1 && sent[0] ? sent[0] : null
}

/** Sign in with the launch data and return the page to open. Throws when the site refuses it. */
export async function enterFromTelegram(launch: string): Promise<string> {
  const app = telegramApp()
  app?.postEvent('web_app_ready', '""')
  app?.postEvent('web_app_expand', '""')
  const next = new URLSearchParams(window.location.search).get('next') ?? '/'
  return signInWithTelegram(launch, next, window.parent !== window)
}

export function getInitialSlug(): string {
  if (typeof window === 'undefined') return 'vienna-alps-demo'
  const q = new URLSearchParams(window.location.search).get('canvas')
  return q || (window.location.hash || '').replace(/^#/, '') || 'vienna-alps-demo'
}
export async function copyText(text: string): Promise<boolean> {
  try { await navigator.clipboard.writeText(text); return true } catch { /* degrade below */ }
  try {
    const ta = document.createElement('textarea')
    ta.value = text; ta.style.position = 'fixed'; ta.style.opacity = '0'
    document.body.appendChild(ta); ta.select()
    const okFlag = document.execCommand('copy'); ta.remove(); return okFlag
  } catch { return false }
}
