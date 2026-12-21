import { useCallback, useEffect, useMemo, useState, useSyncExternalStore } from 'react'
import { LangContext, pickBi, type Lang } from './i18n'
import { getHostBadge, getInitialSlug } from './hostAdapter'
import { loadCanvas, loadCanvases } from './api'
import { tripMeta, demoCanvasBySlug, type EvidenceEntry } from './fixtures'
import { BudgetView } from './views/BudgetView'
import { BoulderingView } from './views/BoulderingView'
import { EvidenceGraphView } from './views/EvidenceGraphView'
import { BridgeView } from './views/BridgeView'

import { TopicDocView, type TopicBlock } from './views/TopicDocView'

type Canvas = Record<string, unknown>
type Catalog = Awaited<ReturnType<typeof loadCanvases>>
const bridgeTab = { slug: 'copy-bridge', title: { zh: 'CopyBridge', en: 'CopyBridge' } }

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
  const [requested, setTab] = useState(getInitialSlug)
  const [loaded, setLoaded] = useState<{ tab: string; data: Canvas | null } | null>(null)
  const [catalog, setCatalog] = useState<Catalog | null>(null)
  useEffect(() => {
    let active = true
    void loadCanvases().then(res => { if (active) setCatalog(res) })
    return () => { active = false }
  }, [])
  const source = catalog?.source
  const meta: NonNullable<Catalog['tripMeta']> = catalog?.tripMeta ?? tripMeta
  const tabs = [...(catalog?.data ?? []), bridgeTab]
  const tab = tabs.some(item => item.slug === requested) ? requested : tabs[0].slug
  const canvas = loaded?.tab === tab ? loaded.data : undefined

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
    const onHash = () => setTab(window.location.hash.slice(1))
    window.addEventListener('hashchange', onHash)
    return () => window.removeEventListener('hashchange', onHash)
  }, [])

  const activate = useCallback((id: string) => {
    setTab(id)
    try {
      window.history.replaceState(null, '', `#${id}`)
    } catch { /* history API may be unavailable in sandboxed frames */ }
  }, [])

  useEffect(() => {
    if (!catalog || tab === bridgeTab.slug) return
    if (source === 'demo') {
      setLoaded({ tab, data: demoCanvasBySlug[tab] as Canvas })
      return
    }
    let active = true
    void loadCanvas(tab).then(res => {
      if (active) setLoaded({ tab, data: res.source === 'live' ? res.data : null })
    })
    return () => { active = false }
  }, [tab, catalog, source])

  const hostBadge = useSyncExternalStore(subscribeHost, getHostBadge)
  if (!catalog) return <Loading t={t} />
  if (catalog.status === 401) return <a href="/_gate/unlock?next=/app/">{t('重新解锁', 'Unlock')}</a>

  return (
    <LangContext.Provider value={langValue}>
      <div className="shell">
        <header className="topbar">
          <div className="topbar-inner">
            <span className="brand">TripWright</span>
            {catalog.tripMeta && <a href="/">{t('行程首页', 'Overview')}</a>}
            <span className="muted small">{pickBi(meta.title, lang)} · {meta.dates || [meta.start, meta.end].filter(Boolean).join(' – ')}</span>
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
            {tabs.map((item) => (
              <button
                key={item.slug}
                title={pickBi(item.title, lang)}
                type="button"
                className={tab === item.slug ? 'tab active' : 'tab'}
                aria-current={tab === item.slug ? 'page' : undefined}
                onClick={() => activate(item.slug)}
              >
                {pickBi(item.title, lang)}
              </button>
            ))}
          </nav>
        </header>

        <main>
          {tab === bridgeTab.slug ? <BridgeView tripId={catalog.tripMeta?.trip_id} />
            : canvas === undefined ? <Loading t={t} />
            : canvas ? <CanvasView key={tab} ir={canvas} tripId={meta.trip_id} />
            : <a href="/app/">{t('画布加载失败，请重新打开', 'Reload the canvas')}</a>}
        </main>
        <footer>
          {catalog.tripMeta ? t('实时云端数据 · 零 eval · 纯整数分值求值', 'Live cloud data · zero eval · integer cents')
            : t('虚构演示数据 · 零 eval · 纯整数分值求值', 'Fictional demo · zero eval · integer cents')}
        </footer>
      </div>
    </LangContext.Provider>
  )
}

function Loading({ t }: { t: (zh: string, en: string) => string }) {
  return <p className="muted">{t('正在加载画布…', 'Loading canvas...')}</p>
}

function CanvasView({ ir, tripId }: { ir: Canvas; tripId: string }) {
  const elements = ir.elements as Record<string, { type: string; props: Canvas; children?: string[] }>
  const root = elements?.[String(ir.root ?? 'root')]
  const blocks = (root?.children ?? []).map(id => elements[id]).filter(Boolean)
  const props = (type: string) => blocks.find(block => block.type === type)?.props
  const ledger = (ir.state as { _ledger?: { evidence?: Record<string, EvidenceEntry> } })?._ledger
  const evidence = ledger?.evidence ?? {}
  if (props('TripCostWorkbench') || props('BudgetWorkbench')) return <BudgetView ir={ir} tripId={tripId} />
  const spots = props('SpotCardGrid')
  if (spots) return <BoulderingView cards={irCardsToGymCards(spots)} evidence={evidence}
    title={ir.title} summary={ir.summary} slug={String(ir.slug)} />
  const graph = props('EvidenceGraphView')?.graph
  if (graph) return <EvidenceGraphView graph={graph as React.ComponentProps<typeof EvidenceGraphView>['graph']} />
  return <TopicDocView ir={ir} blocks={blocks as TopicBlock[]} />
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
    metroDirect: c.metroDirect ?? false,
    hasShoeRental: c.hasShoeRental ?? c.rentalPrice != null,
    beginnerFriendly: c.beginnerFriendly ?? false,
    entryPrice: c.entryPrice ? norm(c.entryPrice, false) : null,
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
