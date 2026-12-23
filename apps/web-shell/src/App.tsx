import { Fragment, useCallback, useEffect, useMemo, useState } from 'react'
import { LangContext, detectLang, pickBi, saveLang, type Lang } from './i18n'
import { getInitialSlug } from './hostAdapter'
import { loadCanvas, loadCanvases } from './api'
import { tripMeta, demoCanvasBySlug, type EvidenceEntry } from './fixtures'
import { BudgetView } from './views/BudgetView'
import { BoulderingView } from './views/BoulderingView'
import { EvidenceGraphView } from './views/EvidenceGraphView'
import { BridgeView } from './views/BridgeView'

import { TopicDocView, type TopicBlock } from './views/TopicDocView'

type Canvas = Record<string, unknown>
type Catalog = Awaited<ReturnType<typeof loadCanvases>>
const bridgeTab = { slug: 'copy-bridge', title: { zh: '问别的 AI', en: 'Ask another AI' } }

export function App() {
  const [lang, setLangState] = useState<Lang>(detectLang)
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
    saveLang(next)
    setLangState(next)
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

  const tripTitle = pickBi(meta.title, lang)
  useEffect(() => {
    document.documentElement.lang = lang === 'zh' ? 'zh-CN' : 'en'
    document.title = catalog ? `${tripTitle} · TripWright` : 'TripWright'
  }, [lang, catalog, tripTitle])

  const door = catalog?.status !== 401 ? null
    : catalog.locked ? '/_gate/unlock?next=/app/'
    : `/auth/login?next=${encodeURIComponent('/app/' + window.location.search)}`
  useEffect(() => { if (door) window.location.replace(door) }, [door])

  if (!catalog) return <Loading t={t} />
  if (door) return <p className="shell"><a href={door}>{t('请先登录', 'Please sign in')}</a></p>
  if (catalog.failed) return <p className="shell"><a href="/">{catalog.status === 404
    ? t('你的账号里没有这趟行程，回到我的行程', 'Your account has no such trip. Back to your trips')
    : t('这趟行程现在打不开，回到我的行程再试', 'This trip cannot be opened right now. Go back to your trips and try again')}</a></p>
  if (catalog.unplanned) return <p className="shell"><a href={`/trips/${encodeURIComponent(meta.trip_id)}`}>{t('这趟还没有安排，先去加一条', 'Nothing is planned yet. Add the first line')}</a></p>
  if (catalog.noTrips) return <p className="shell"><a href="/">{t('还没有行程，先去建一趟', 'No trips yet. Create one first')}</a></p>

  return (
    <LangContext.Provider value={langValue}>
      <div className="shell">
        <header className="topbar">
          <div className="topbar-inner">
            <span className="brand">TripWright</span>
            {catalog.tripMeta && <a href={catalog.signedIn ? `/trips/${encodeURIComponent(meta.trip_id)}` : '/'}>{t('返回行程', 'Back to the trip')}</a>}
            <span className="muted small">{tripTitle} · {meta.dates || [meta.start, meta.end].filter(Boolean).join(' – ')}</span>
            <div className="topbar-right">
              {source === 'demo' && <span className="badge assumption">{t('示例（虚构）', 'Example (fictional)')}</span>}
              <div className="lang" role="group" aria-label={t('语言', 'Language')}>
                <button type="button" className={lang === 'zh' ? 'pressed' : ''} aria-pressed={lang === 'zh'} onClick={() => setLang('zh')}>中文</button>
                <button type="button" className={lang === 'en' ? 'pressed' : ''} aria-pressed={lang === 'en'} onClick={() => setLang('en')}>EN</button>
              </div>
            </div>
          </div>
          <nav className="tabs" aria-label={t('行程页面', 'Trip pages')}>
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
            : <a href="/app/">{t('这一页没有打开，点这里重试', 'This page did not load. Try again')}</a>}
        </main>
        <footer>
          {t('票价和营业时间会变，出发前请看官方页面。', 'Prices and opening hours change; check the official page before you go.')}
        </footer>
      </div>
    </LangContext.Provider>
  )
}

function Loading({ t }: { t: (zh: string, en: string) => string }) {
  return <p className="muted">{t('正在打开…', 'Loading…')}</p>
}

export function CanvasView({ ir, tripId }: { ir: Canvas; tripId: string }) {
  const elements = ir.elements as Record<string, { type: string; props: Canvas; children?: string[] }>
  const root = elements?.[String(ir.root ?? 'root')]
  const blocks = (root?.children ?? []).map(id => elements[id]).filter(Boolean)
  const props = (type: string) => blocks.find(block => block.type === type)?.props
  const ledger = (ir.state as { _ledger?: { evidence?: Record<string, EvidenceEntry> } })?._ledger
  const evidence = ledger?.evidence ?? {}
  const views: Record<string, React.ReactNode> = {}
  const budget = ['TripCostWorkbench', 'BudgetWorkbench'].find(props)
  if (budget) views[budget] = <BudgetView ir={ir} tripId={tripId} />
  const spots = props('SpotCardGrid')
  if (spots) views.SpotCardGrid = <BoulderingView cards={irCardsToGymCards(spots)} evidence={evidence}
    title={ir.title} summary={ir.summary} />
  const graph = props('EvidenceGraphView')?.graph
  if (graph) views.EvidenceGraphView = <EvidenceGraphView graph={graph as React.ComponentProps<typeof EvidenceGraphView>['graph']} />
  // A page may hold more than its main view: whatever is not drawn above still has to be read.
  const rest = blocks.filter(({ type }) => !(type in views)) as TopicBlock[]
  const drawn = Object.entries(views)
  return (
    <>
      {drawn.map(([type, view]) => <Fragment key={type}>{view}</Fragment>)}
      {rest.length || !drawn.length ? <TopicDocView ir={ir} blocks={rest} heading={!drawn.length} /> : null}
    </>
  )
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
