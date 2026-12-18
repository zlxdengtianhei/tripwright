/** Multi-host thin adapter: one build for Web/PWA/Telegram Mini App/MCP Apps.
 * Detects host once; TMA auto-auths via POST /api/v1/auth/telegram; MCP hosts
 * get a JSON-RPC postMessage tool-call bridge; copyText degrades gracefully. */
import { authTelegram } from './api'
export type HostKind = 'telegram' | 'mcp-app' | 'web'
export interface HostInfo {
  kind: HostKind
  telegramUser: string | null
  callTool: ((method: string, params: Record<string, unknown>) => Promise<unknown>) | null
}
declare global {
  interface Window { Telegram?: { WebApp?: { initData?: string; ready?: () => void; expand?: () => void; initDataUnsafe?: { user?: { id?: number } } } } }
}
let rpcSeq = 1
function callToolBridge(method: string, params: Record<string, unknown>): Promise<unknown> {
  return new Promise((resolve, reject) => {
    const id = rpcSeq++
    const onMsg = (ev: MessageEvent) => {
      const d = ev.data as Record<string, unknown> | null
      if (ev.source === window.parent && d && d.jsonrpc === '2.0' && d.id === id) {
        window.removeEventListener('message', onMsg)
        d.error ? reject(new Error(String(d.error))) : resolve(d.result)
      }
    }
    window.addEventListener('message', onMsg)
    window.parent.postMessage({ jsonrpc: '2.0', id, method, params }, '*')
  })
}
function detect(): HostInfo {
  if (typeof window === 'undefined') return { kind: 'web', telegramUser: null, callTool: null }
  const tg = window.Telegram?.WebApp
  if (tg && typeof tg.initData === 'string' && tg.initData.length > 0) {
    tg.ready?.(); tg.expand?.()
    void authTelegram(tg.initData).then(userId => {
      host.telegramUser = userId
      window.dispatchEvent(new Event('hostchange'))
    })
    return { kind: 'telegram', telegramUser: null, callTool: null }
  }
  const framed = window.parent !== window
  const mcp = framed && (/[?&]host=mcp\b/.test(window.location.search) || window.name.startsWith('mcp-app'))
  if (framed) window.addEventListener('message', (ev) => {
    const d = ev.data as Record<string, unknown> | null
    if (ev.source === window.parent && d?.jsonrpc === '2.0' && d.method === 'ui/initialize') {
      host.kind = 'mcp-app'
      window.dispatchEvent(new Event('hostchange'))
    }
  })
  return mcp ? { kind: 'mcp-app', telegramUser: null, callTool: callToolBridge }
    : { kind: 'web', telegramUser: null, callTool: framed ? callToolBridge : null }
}
export const host: HostInfo = detect()
export function getHostBadge(): string {
  return host.kind === 'telegram' ? (host.telegramUser ?? 'Telegram') : host.kind === 'mcp-app' ? 'MCP App' : 'Web'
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
