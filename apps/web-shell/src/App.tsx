import { useCallback, useEffect, useMemo, useState, useSyncExternalStore } from 'react'
import { LangContext, pickBi, type Lang } from './i18n'
import { getHostBadge, getInitialSlug } from './hostAdapter'
import { loadCanvas, loadCanvases, type DataSource } from './api'
import { demoLedger, gymCards, evidenceGraph, tripMeta } from './fixtures'
import { BudgetView } from './views/BudgetView'
import { BoulderingView } from './views/BoulderingView'
import { EvidenceGraphView } from './views/EvidenceGraphView'
import { BridgeView } from './views/BridgeView'

type TabId = 'vienna-alps-demo' | 'vienna-bouldering' | 'evidence-graph' | 'copy-bridge'

const TABS: Array<{ id: TabId; zh: string; en: string }> = [
  { id: 'vienna-alps-demo', zh: '预算计算器', en: 'Budget' },
  { id: 'vienna-bouldering', zh: '抱石专题', en: 'Bouldering' },
  { id: 'evidence-graph', zh: '证据图谱', en: 'Evidence' },
  { id: 'copy-bridge', zh: 'CopyBridge', en: 'CopyBridge' },
]

function subscribeHost(refresh: () => void) {
  window.addEventListener('hostchange', refresh)
  return () => window.removeEventListener('hostchange', refresh)
}

export function App() {
  const [lang, setLangState] = useState<Lang>(() => {
    try {
      return window.localStorage.getItem('tw-lang') === 'en' ? 'en' : 'zh'
    } catch {
      return 'zh'
    }
  })
  const [tab, setTab] = useState<TabId>(() => normalizeTab(getInitialSlug()))
  const [loaded, setLoaded] = useState<{ tab: TabId; data: Record<string, unknown> | null } | null>(null)
  const canvas = loaded?.tab === tab ? loaded.data : null
  const [catalog, setCatalog] = useState<Awaited<ReturnType<typeof loadCanvases>>['data']>([])
  useEffect(() => { void loadCanvases().then(res => setCatalog(res.data)) }, [])
  const [source, setSource] = useState<DataSource>('demo')

  const setLang = useCallback((next: Lang) => {
    setLangState(next)
    try {
      window.localStorage.setItem('tw-lang', next)
    } catch { /* storage may be unavailable */ }
  }, [])

  const t = useCallback((zh: string, en: string) => (lang === 'zh' ? zh : en), [lang])
  const langValue = useMemo(() => ({ lang, setLang, t }), [lang, setLang, t])

  // Hash sync: clicking tabs updates the URL hash; back/forward updates the tab.
  useEffect(() => {
    const onHash = () => setTab(normalizeTab(window.location.hash.replace(/^#/, '')))
    window.addEventListener('hashchange', onHash)
    return () => window.removeEventListener('hashchange', onHash)
  }, [])

  const activate = useCallback((id: TabId) => {
    setTab(id)
    try {
      window.history.replaceState(null, '', `#${id}`)
    } catch { /* history API may be unavailable in sandboxed frames */ }
  }, [])

  // Load the active canvas from the live API with graceful fixture fallback.
  useEffect(() => {
    if (tab === 'copy-bridge') return
    let cancelled = false
    void loadCanvas(tab).then((res) => {
      if (cancelled) return
      setSource(res.source)
      setLoaded({ tab, data: res.data })
    })
    return () => {
      cancelled = true
    }
  }, [tab])

  const hostBadge = useSyncExternalStore(subscribeHost, getHostBadge)

  return (
    <LangContext.Provider value={langValue}>
      <div className="shell">
        <header className="topbar">
          <div className="topbar-inner">
            <span className="brand">TripWright</span>
            <span className="muted small">{pickBi(tripMeta.title, lang)} · {tripMeta.dates}</span>
            <div className="topbar-right">
              <span className="badge" title={t('当前宿主', 'Active host')}>{hostBadge}</span>
              <span
                className={source === 'live' ? 'badge verified' : 'badge assumption'}
                title={t('数据来源：实时云端 API 或内置演示数据', 'Data source: live cloud API or built-in demo data')}
              >
                {source === 'live' ? t('实时云端 API', 'Live cloud API') : t('内置演示数据', 'Built-in demo data')}
              </span>
              <div className="lang" role="group" aria-label="Language">
                <button type="button" className={lang === 'zh' ? 'pressed' : ''} aria-pressed={lang === 'zh'} onClick={() => setLang('zh')}>中文</button>
                <button type="button" className={lang === 'en' ? 'pressed' : ''} aria-pressed={lang === 'en'} onClick={() => setLang('en')}>EN</button>
              </div>
            </div>
          </div>
          <nav className="tabs" aria-label={t('视图导航', 'View navigation')}>
            {TABS.map((item) => (
              <button
                key={item.id}
                title={pickBi(catalog.find(c => c.slug === item.id)?.title, lang)}
                type="button"
                className={tab === item.id ? 'tab active' : 'tab'}
                aria-current={tab === item.id ? 'page' : undefined}
                onClick={() => activate(item.id)}
              >
                {lang === 'zh' ? item.zh : item.en}
              </button>
            ))}
          </nav>
        </header>

        <main>
          {tab === 'vienna-alps-demo' ? (
            canvas ? <BudgetView ir={canvas} tripId={tripMeta.trip_id} /> : <Loading t={t} />
          ) : null}
          {tab === 'vienna-bouldering' ? (
            <BoulderingView cards={liveOrDemo(canvas, source, 'SpotCardGrid', gymCards, irCardsToGymCards)} evidence={ledgerEvidence(canvas, source)} />
          ) : null}
          {tab === 'evidence-graph' ? (
            <EvidenceGraphView graph={liveOrDemo(canvas, source, 'EvidenceGraphView', evidenceGraph, (props) => props.graph as never)} />
          ) : null}
          {tab === 'copy-bridge' ? <BridgeView /> : null}
        </main>

        <footer>
          {t(
            'TripWright 六端同源薄壳 · React 19 + Vite · 零 eval · 纯整数分值求值 · 全部示例数据 100% 虚构',
            'TripWright six-surface thin shell · React 19 + Vite · zero eval · pure integer cents · all demo data 100% fictional',
          )}
        </footer>
      </div>
    </LangContext.Provider>
  )
}

function Loading({ t }: { t: (zh: string, en: string) => string }) {
  return <p className="muted">{t('正在加载画布…', 'Loading canvas...')}</p>
}

function normalizeTab(raw: string): TabId {
  const known: TabId[] = ['vienna-alps-demo', 'vienna-bouldering', 'evidence-graph', 'copy-bridge']
  return (known.find((k) => k === raw) ?? 'vienna-alps-demo') as TabId
}

/** First element of the given type from a canvas IR (compiler element shape). */
function firstElement(canvas: Record<string, unknown> | null, type: string): Record<string, unknown> | null {
  if (!canvas) return null
  const elements = (canvas as { elements?: Record<string, { type?: string; props?: Record<string, unknown> }> }).elements ?? {}
  const rootKey = typeof (canvas as { root?: string }).root === 'string' ? (canvas as { root: string }).root : 'root'
  const children = (elements[rootKey]?.props as { children?: string[] } | undefined)?.children
    ?? (elements[rootKey] as { children?: string[] } | undefined)?.children
  for (const eid of children ?? []) {
    const el = elements[eid]
    if (el && el.type === type && el.props) return el.props
  }
  for (const el of Object.values(elements)) {
    if (el && el.type === type && el.props) return el.props
  }
  return null
}

/** Use live-IR-derived data when the backend answered; otherwise the fixture. */
function liveOrDemo<T, R>(
  canvas: Record<string, unknown> | null,
  source: DataSource,
  type: string,
  fallback: T,
  adapt: (props: Record<string, unknown>) => R,
): R | T {
  if (source === 'live' && canvas) {
    const props = firstElement(canvas, type)
    if (props) return adapt(props)
  }
  return fallback
}

function ledgerEvidence(canvas: Record<string, unknown> | null, source: DataSource) {
  if (source === 'live' && canvas) {
    const ev = (canvas as { state?: { _ledger?: { evidence?: Record<string, import('./fixtures').EvidenceEntry> } } }).state?._ledger?.evidence
    if (ev && Object.keys(ev).length > 0) return ev
  }
  return demoLedger.evidence
}

type IrCard = {
  id?: string
  name?: string
  area?: string
  entryPrice?: { fareId?: string | null; amountMinor?: number; currency?: string; evidenceId?: string | null; stale?: boolean; assumption?: boolean }
  rentalPrice?: { fareId?: string | null; amountMinor?: number; currency?: string; evidenceId?: string | null; stale?: boolean; assumption?: boolean } | null
  hoursEvidenceId?: string
  hoursText?: string
  hoursStale?: boolean
  transit?: unknown
  highlights?: unknown[]
  recommended?: boolean
  recommendReason?: unknown
  url?: string
  metroDirect?: boolean
  hasShoeRental?: boolean
  beginnerFriendly?: boolean
}

function irCardsToGymCards(props: Record<string, unknown>): import('./fixtures').GymCard[] {
  const bi = (v: unknown): { zh: string; en: string } => {
    if (v && typeof v === 'object') {
      const o = v as { zh?: unknown; en?: unknown }
      return { zh: String(o.zh ?? o.en ?? ''), en: String(o.en ?? o.zh ?? '') }
    }
    return { zh: String(v ?? ''), en: String(v ?? '') }
  }
  const cards = (props.cards as IrCard[] | undefined) ?? []
  const norm = (p: IrCard['entryPrice'], fallbackAssumption: boolean) => p
    ? { fareId: p.fareId ?? null, amountMinor: p.amountMinor ?? 0, currency: p.currency ?? 'EUR', evidenceId: p.evidenceId ?? null, stale: p.stale ?? false, assumption: p.assumption ?? fallbackAssumption }
    : { fareId: null, amountMinor: 0, currency: 'EUR', evidenceId: null, stale: false, assumption: true }
  return cards.map((c) => ({
    id: c.id ?? 'card',
    name: c.name ?? '',
    area: c.area ?? '',
    metroDirect: c.metroDirect ?? true,
    hasShoeRental: c.hasShoeRental ?? c.rentalPrice != null,
    beginnerFriendly: c.beginnerFriendly ?? true,
    entryPrice: norm(c.entryPrice, false),
    rentalPrice: c.rentalPrice ? norm(c.rentalPrice, false) : null,
    hoursText: c.hoursText ?? '',
    hoursEvidenceId: c.hoursEvidenceId ?? '',
    hoursStale: c.hoursStale ?? false,
    transit: bi(c.transit),
    highlights: (c.highlights ?? []).map(bi),
    recommended: c.recommended ?? false,
    recommendReason: bi(c.recommendReason),
    url: c.url ?? '',
  }))
}
