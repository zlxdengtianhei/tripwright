/**
 * Backend API client with graceful no-backend fallback.
 *
 * Tries the real endpoints first (same-origin or VITE_API_BASE):
 *   GET  /api/v1/canvases                                  -> canvas list
 *   GET  /api/v1/canvases/{slug}                           -> single canvas IR
 *   POST /api/v1/auth/anonymous                            -> anonymous guest token
 *   POST /api/v1/auth/telegram                             -> site session for a Telegram launch
 *   POST /api/v1/copy-bridge/{trip_id}/export              -> privacy-scanned prompt
 *   POST /api/v1/copy-bridge/{trip_id}/import              -> parse & queue reply
 *   GET  /api/v1/copy-bridge/{trip_id}/pending             -> pending review items
 *   POST /api/v1/copy-bridge/{trip_id}/pending/{id}/review -> approve / reject
 * Canvases may use fixtures on missing or invalid responses. CopyBridge only
 * enters offline demo mode without an HTTP response, including during login.
 * HTTP errors and malformed successes stay live failures. Privacy blocks never
 * produce copyable text or a pending draft. Only guest sessions use tab storage.
 */
import { demoCanvases, demoCanvasBySlug, bridgeTripContext, tripMeta, bi } from './fixtures'

const BASE: string = (import.meta.env.VITE_API_BASE as string | undefined) ?? ''
const guestKey = 'tripwright.guest.v1:' + BASE

export type DataSource = 'live' | 'demo'

export interface ApiResult<T> {
  data: T
  source: DataSource
  status: number | null
  error?: string | null
  errorKind?: 'network' | 'server' | 'privacy' | null
}

type Payload = Record<string, unknown>
type HttpResult<T> = { ok: boolean; status: number | null; data: T | null }
type Session = { token: string; userId: string }
type LoginResult = Session | HttpResult<Payload>

function restoreGuest(): Session | null {
  try {
    const saved = JSON.parse(window.sessionStorage.getItem(guestKey) ?? 'null')
    if (typeof saved?.token === 'string' && saved.token && typeof saved.userId === 'string') return saved
  } catch { /* Storage may be disabled or inaccessible in a frame. */ }
  return null
}

let session = restoreGuest()
let inFlightSession: Promise<LoginResult> | null = null

function setSession(value: Session | null) {
  session = value
  try {
    if (value) window.sessionStorage.setItem(guestKey, JSON.stringify(value))
    else window.sessionStorage.removeItem(guestKey)
  } catch { /* Continue with an in-memory session. */ }
}

export function resetSessionForTest() {
  inFlightSession = null
  cookieAccount = false
  setSession(null)
}

async function requestJson<T>(path: string, init?: RequestInit, auth?: Session | null): Promise<HttpResult<T>> {
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), 6000)
  let status: number | null = null
  try {
    const headers = new Headers(init?.headers)
    if (auth) headers.set('Authorization', 'Bearer ' + auth.token)
    const res = await fetch(BASE + path, { ...init, credentials: 'same-origin', headers, signal: controller.signal })
    status = res.status
    if (status === 401 && auth && session === auth) setSession(null)
    const text = await res.text()
    return { ok: res.ok, status, data: text ? JSON.parse(text) as T : null }
  } catch {
    // Invalid JSON or a broken response body must not erase a known HTTP status.
    return { ok: false, status, data: null }
  } finally {
    clearTimeout(timer)
  }
}

function ensureSession(): Promise<LoginResult> {
  if (session) return Promise.resolve(session)
  if (inFlightSession) return inFlightSession
  const login = requestJson<Payload>('/api/v1/auth/anonymous', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ display_name: 'Web Guest' }),
  }).then((res): LoginResult => {
    const token = res.data?.access_token
    const user = res.data?.user as Payload | undefined
    const value = res.ok && typeof token === 'string' && token
      ? { token, userId: String(user?.user_id ?? '') } : null
    if (inFlightSession === login) setSession(value)
    return value ?? { ...res, ok: false }
  }).finally(() => {
    if (inFlightSession === login) inFlightSession = null
  })
  inFlightSession = login
  return login
}

/** Open a site session for whoever Telegram says is here. The answer is where to go; the session is a cookie. */
export async function signInWithTelegram(launch: string, next: string, framed: boolean): Promise<string> {
  const res = await requestJson<Payload>('/api/v1/auth/telegram', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ init_data: launch, next, framed }),
  })
  if (!res.ok || typeof res.data?.next !== 'string') throw new Error(String(res.data?.error ?? 'offline'))
  return res.data.next
}

async function canvasSession() {
  if (inFlightSession) await inFlightSession
  return session
}

type TripMeta = Pick<typeof tripMeta, 'trip_id' | 'title' | 'dates'> & { start?: string; end?: string }
type Catalog = ApiResult<typeof demoCanvases> & {
  tripMeta?: TripMeta
  /** Signed in by the site's own cookie: requests carry it, and no guest account is opened. */
  signedIn?: boolean
  /** Signed in, but the account has no trip yet. */
  noTrips?: boolean
  /** The site answered and has no such trip for this person, or could not read it. The example must not stand in for it. */
  failed?: boolean
  /** This trip exists and nothing is planned in it yet. */
  unplanned?: boolean
  /** The whole site waits behind a passcode. */
  locked?: boolean
}
type CatalogReply = { canvases?: typeof demoCanvases; trip_meta?: TripMeta; signed_in?: boolean; error?: string }

let cookieAccount = false

/** The trip in this page's own address. Opening it changes nothing on the server, so every request names it. */
function ofThisTrip(path: string): string {
  const trip = new URLSearchParams(window.location.search).get('trip')
  return trip ? `${path}?trip=${encodeURIComponent(trip)}` : path
}

export async function loadCanvases(): Promise<Catalog> {
  const res = await requestJson<typeof demoCanvases | CatalogReply>(ofThisTrip('/api/v1/canvases'), undefined, await canvasSession())
  const reply = Array.isArray(res.data) ? { canvases: res.data } as CatalogReply : res.data
  const list = reply?.canvases
  cookieAccount = res.ok && reply?.signed_in === true
  if (res.ok && Array.isArray(list) && list.length > 0) {
    return { data: list, source: 'live', status: res.status, tripMeta: reply?.trip_meta, signedIn: cookieAccount }
  }
  return {
    data: demoCanvases, source: 'demo', status: res.status,
    noTrips: cookieAccount && !reply?.trip_meta, unplanned: cookieAccount && !!reply?.trip_meta, tripMeta: reply?.trip_meta,
    failed: res.status !== 401 && ((res.status ?? 0) >= 500 || (!res.ok && !!reply?.error)),
    locked: reply?.error === 'site_passcode_required',
  }
}

export async function loadCanvas(slug: string): Promise<ApiResult<Record<string, unknown> | null>> {
  const res = await requestJson<Record<string, unknown>>(ofThisTrip(`/api/v1/canvases/${encodeURIComponent(slug)}`), undefined, await canvasSession())
  if (res.ok && res.data && typeof res.data === 'object') {
    const inner = res.data.render_ir
    const ir = inner && typeof inner === 'object' ? (inner as Record<string, unknown>) : res.data
    return { data: ir, source: 'live', status: res.status }
  }
  const fallback = demoCanvasBySlug[slug]
  if (fallback) return { data: fallback as Record<string, unknown>, source: 'demo', status: res.status }
  return { data: null, source: 'demo', status: res.status }
}

// ---------------------------------------------------------------------------
// CopyBridge: zero-model-fee external AI bridging (pack / ingest / review)
// ---------------------------------------------------------------------------

export interface BridgePack {
  promptText: string
  charCount: number
  replyMarkers: [string, string]
  blocked?: boolean
  warnings?: string[]
}

export interface BridgeItem {
  kind: string
  summary: string
  day?: string | null
}

export interface BridgePending {
  id: string
  createdAt: string
  summary: string
  items: BridgeItem[]
  status: 'pending_review' | 'blocked_privacy'
  warnings: string[]
}

/** What approving a reply did to the trip. Without it the site is a read-only preview and nothing changed. */
export interface BridgeApplied {
  version: number | null
  saved: number
  /** Suggestions that move the itinerary: kept as requests, not carried out. */
  left_to_plan: { summary: string; day: string | null }[]
}

const REPLY_BEGIN = '---TRIPWRIGHT-REPLY-BEGIN---'
const REPLY_END = '---TRIPWRIGHT-REPLY-END---'

export function buildLocalPromptBundle(question: string): { promptText: string; charCount: number } {
  const c = bridgeTripContext
  const lines: string[] = [
    `【TripWright 行程上下文｜${c.title}】`,
    `- 行程 ID：${c.trip_id}`,
    `- 日期：${c.dates}`,
    `- 区域：${c.areas.join(', ')}`,
    `- 同行概况：${c.travelers}`,
    '',
    '【已确认约束与偏好】',
    ...c.constraints.map((s) => `- ${s}`),
    '',
    '【当前日程摘要】',
    ...c.days.map((s) => `- ${s}`),
    '',
    '【待核实事项】',
    ...c.open_questions.map((s) => `- ${s}`),
  ]
  if (question.trim()) lines.push('', '【我这次想问的问题】', question.trim())
  lines.push(
    '',
    '【回复格式提示（可选）】',
    '请把回复包在下面的标记之间，并尽量按 JSON 结构给出：',
    `${REPLY_BEGIN}`,
    JSON.stringify(
      {
        trip_id: c.trip_id,
        summary: '一句话结论',
        requirements: ['新增偏好或硬约束'],
        todos: ['需要去官网核验的事项'],
        places: [{ name: '候选地点', note: '推荐理由' }],
        schedule_suggestions: [{ day: '2027-02-11', change: '建议调整内容' }],
      },
      null,
      2,
    ),
    REPLY_END,
  )
  const promptText = lines.join('\n')
  return { promptText, charCount: promptText.length }
}

function normalizePendingItem(raw: Record<string, unknown>): BridgePending | null {
  const nested = raw.parsed && typeof raw.parsed === 'object' ? (raw.parsed as Record<string, unknown>) : raw
  const id = String(raw.import_id ?? raw.id ?? '').trim()
  const rawStatus = String(nested.status ?? raw.status ?? '')
  const status: 'pending_review' | 'blocked_privacy' =
    rawStatus === 'blocked_privacy' ? 'blocked_privacy' : 'pending_review'
  if (!id && status !== 'blocked_privacy') return null
  const createdAt = String(raw.created_at ?? raw.createdAt ?? '').slice(0, 19).replace('T', ' ')
  const itemsRaw = Array.isArray(nested.items) ? nested.items : []
  const items: BridgeItem[] = itemsRaw
    .filter((entry): entry is Record<string, unknown> => Boolean(entry) && typeof entry === 'object')
    .map((entry) => ({
      kind: String(entry.kind ?? 'raw_note_requirement'),
      summary: String(entry.summary ?? ''),
      day: entry.day != null ? String(entry.day) : null,
    }))
    .filter((entry) => entry.summary.length > 0)
  const warnings = Array.isArray(nested.warnings) ? nested.warnings.map((w) => String(w)) : []
  const summary = String(nested.summary ?? raw.summary ?? '').trim() || (items[0]?.summary ?? '外部 AI 回填草稿')
  return { id: id || 'blocked', createdAt, summary, items, status, warnings }
}

async function bridgeRequest(path: string, body?: Payload, tripId?: string): Promise<HttpResult<Payload>> {
  const auth = cookieAccount ? null : await ensureSession()
  if (auth && !('token' in auth)) return auth
  const tid = encodeURIComponent(tripId ?? tripMeta.trip_id)
  return requestJson<Payload>(`/api/v1/copy-bridge/${tid}/${path}`, body ? {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  } : undefined, auth)
}

function privacyBlocked(res: HttpResult<Payload>) {
  return res.status === 422 || res.data?.error === 'privacy_blocked' || res.data?.status === 'blocked_privacy'
}

function failure<T>(res: HttpResult<Payload>, data: T): ApiResult<T> {
  if (res.status === null) return { data, source: 'demo', status: null, errorKind: 'network' }
  if (privacyBlocked(res)) return { data, source: 'live', status: res.status, errorKind: 'privacy' }
  const detail = [res.data?.message, res.data?.detail, res.data?.error].find(v => typeof v === 'string' && v)
  return {
    data, source: 'live', status: res.status, errorKind: 'server',
    error: `HTTP ${res.status} · ${detail || 'Invalid response'}`,
  }
}

export async function bridgePack(question: string, tripId?: string, lang: 'zh' | 'en' = 'zh'): Promise<ApiResult<BridgePack>> {
  const res = await bridgeRequest('export', { question, lang }, tripId)
  const replyMarkers: [string, string] = [REPLY_BEGIN, REPLY_END]
  const empty = { promptText: '', charCount: 0, replyMarkers }
  if (res.status === null) {
    if (tripId && tripId !== tripMeta.trip_id) return failure(res, empty)
    const { findings } = localPrivacyScan(question)
    return failure<BridgePack>(res, findings.length
      ? { ...empty, blocked: true, warnings: findings }
      : { ...buildLocalPromptBundle(question), replyMarkers })
  }
  if (privacyBlocked(res)) return failure(res, { ...empty, blocked: true, warnings: ['privacy_blocked'] })
  const promptText = res.data?.promptText ?? res.data?.prompt_text
  if (!res.ok || typeof promptText !== 'string' || !promptText) return failure(res, { ...empty, blocked: false })
  const length = res.data?.charCount ?? res.data?.char_count
  return {
    data: { promptText, charCount: typeof length === 'number' ? length : promptText.length, replyMarkers },
    source: 'live', status: res.status,
  }
}

/** Local privacy interception: mask email/phone/token-like fragments. */
export function localPrivacyScan(text: string): { sanitized: string; findings: string[] } {
  const patterns: Array<[RegExp, string]> = [
    [/[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/g, '邮箱地址'],
    [/\b(?:\+?\d[\d\s-]{7,}\d)\b/g, '疑似电话号码'],
    [/\b(?:sk-|ghp_|gho_|AKIA)[A-Za-z0-9_-]{8,}/g, '疑似密钥/令牌'],
    [/\b\d{6}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx]\b/g, '疑似身份证号'],
    [/\b(?:\d[ -]?){13,19}\b/g, '疑似银行卡号'],
    [/(?:订单号|确认码|预订号|证件号|护照号|PNR|confirmation)[:：\s#-]*[A-Za-z0-9-]{4,}/gi, '疑似订单或证件编号'],
    [/\b[A-Z]{2}\d{6,}[A-Z0-9]*\b/g, '疑似订单或票据编号'],
  ]
  let sanitized = text
  const findings: string[] = []
  for (const [re, label] of patterns) {
    const hits = text.match(re)
    if (hits) {
      findings.push(`${label} ×${hits.length}`)
      sanitized = sanitized.replace(re, (m) => '●'.repeat(Math.min(m.length, 8)))
    }
  }
  return { sanitized, findings }
}

export function parseLocalReply(rawText: string): { items: BridgeItem[]; summary: string; warnings: string[] } {
  const { sanitized, findings } = localPrivacyScan(rawText)
  const warnings: string[] = []
  if (findings.length > 0) warnings.push(`已本地拦截并掩码：${findings.join('、')}`)
  let payload: Record<string, unknown> | null = null
  const markerMatch = sanitized.includes(REPLY_BEGIN)
    ? sanitized.slice(sanitized.indexOf(REPLY_BEGIN) + REPLY_BEGIN.length, sanitized.lastIndexOf(REPLY_END))
    : sanitized
  const jsonStart = markerMatch.indexOf('{')
  const jsonEnd = markerMatch.lastIndexOf('}')
  if (jsonStart >= 0 && jsonEnd > jsonStart) {
    try {
      payload = JSON.parse(markerMatch.slice(jsonStart, jsonEnd + 1)) as Record<string, unknown>
    } catch {
      warnings.push('未识别出结构化 JSON，已按纯文本备注入队')
    }
  }
  const items: BridgeItem[] = []
  if (payload) {
    for (const key of ['requirements', 'todos']) {
      const arr = Array.isArray(payload[key]) ? (payload[key] as unknown[]) : []
      for (const raw of arr) {
        const s = typeof raw === 'string' ? raw : String((raw as Record<string, unknown>)?.summary ?? '')
        if (s.trim()) items.push({ kind: key === 'todos' ? 'verification_todo' : 'requirement', summary: s.trim() })
      }
    }
    const places = Array.isArray(payload.places) ? (payload.places as unknown[]) : []
    for (const raw of places) {
      const p = raw as Record<string, unknown>
      const name = String(p?.name ?? '').trim()
      if (name) items.push({ kind: 'candidate_place', summary: name, day: null })
    }
    const sched = Array.isArray(payload.schedule_suggestions) ? (payload.schedule_suggestions as unknown[]) : []
    for (const raw of sched) {
      const p = raw as Record<string, unknown>
      const change = String(p?.change ?? '').trim()
      if (change) items.push({ kind: 'schedule_suggestion', summary: change, day: p?.day ? String(p.day) : null })
    }
  }
  const summary = payload && typeof payload.summary === 'string' && payload.summary.trim()
    ? payload.summary.trim()
    : sanitized.trim().slice(0, 120)
  if (!payload && sanitized.trim()) {
    items.push({ kind: 'raw_note_requirement', summary: sanitized.trim().slice(0, 200) })
  }
  return { items, summary, warnings }
}

let localPendingSeq = 1

export async function bridgeIngest(rawText: string, tripId?: string): Promise<ApiResult<BridgePending | null>> {
  const res = await bridgeRequest('import', { raw_text: rawText }, tripId)
  const findings = res.status === null ? localPrivacyScan(rawText).findings : []
  if (privacyBlocked(res) || findings.length) {
    return failure<BridgePending>(res, {
      id: '', createdAt: '', summary: '', items: [], status: 'blocked_privacy',
      warnings: findings.length ? findings : ['privacy_blocked'],
    })
  }
  if (res.status !== null) {
    const mapped = res.ok && res.data && normalizePendingItem(res.data)
    return mapped ? { data: mapped, source: 'live', status: res.status } : failure(res, null)
  }
  if (tripId && tripId !== tripMeta.trip_id) return failure(res, null)
  const parsed = parseLocalReply(rawText)
  return failure<BridgePending>(res, {
    id: `local-${localPendingSeq++}`,
    createdAt: new Date().toISOString().slice(0, 19).replace('T', ' '),
    summary: parsed.summary || '（空回复）',
    items: parsed.items, status: 'pending_review', warnings: parsed.warnings,
  })
}

export async function bridgePending(tripId?: string): Promise<ApiResult<BridgePending[]>> {
  const res = await bridgeRequest('pending', undefined, tripId)
  const list = Array.isArray(res.data) ? res.data : res.data?.pending
  if (!res.ok || privacyBlocked(res) || !Array.isArray(list)) return failure(res, [])
  const mapped = list
    .filter((row): row is Payload => Boolean(row) && typeof row === 'object')
    .map(normalizePendingItem)
    .filter((row): row is BridgePending => row !== null)
  return { data: mapped, source: 'live', status: res.status }
}

export async function bridgeReview(id: string, action: 'accept' | 'reject', tripId?: string): Promise<ApiResult<{ reviewed: string; action: string; applied: BridgeApplied | null } | null>> {
  const res = await bridgeRequest(`pending/${encodeURIComponent(id)}/review`, {
    decision: action === 'accept' ? 'approve' : 'reject',
  }, tripId)
  if (!res.ok || privacyBlocked(res) || (res.data?.import_id ?? res.data?.reviewed) !== id) return failure(res, null)
  return { data: { reviewed: id, action, applied: (res.data?.applied as BridgeApplied | null | undefined) ?? null }, source: 'live', status: res.status }
}

export const apiSourceLabels = bi('实时云端 API', 'Live cloud API')
