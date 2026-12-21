import { useMemo, useState } from 'react'
import { pickBi, useLang } from '../i18n'
import { PriceChip, EvidenceDrawer, type EvidenceEntry } from '../components/Evidence'
import { gymCards, demoLedger, type GymCard } from '../fixtures'

type FilterKey = 'metroDirect' | 'hasShoeRental' | 'beginnerFriendly'

const FILTERS: Array<{ key: FilterKey; zh: string; en: string }> = [
  { key: 'metroDirect', zh: '地铁直达', en: 'Direct metro' },
  { key: 'hasShoeRental', zh: '含租鞋', en: 'Shoe rental' },
  { key: 'beginnerFriendly', zh: '初学友好', en: 'Beginner friendly' },
]

type Props = {
  cards?: GymCard[]
  evidence?: Record<string, EvidenceEntry>
  title?: unknown
  summary?: unknown
  slug?: string
}

export function BoulderingView({ cards = gymCards, evidence = demoLedger.evidence, title, summary, slug }: Props = {}) {
  const { lang, t } = useLang()
  const [active, setActive] = useState<Set<FilterKey>>(new Set())
  const [drawer, setDrawer] = useState<EvidenceEntry | null>(null)

  const visible = useMemo(
    () => cards.filter((g) => FILTERS.every((f) => !active.has(f.key) || g[f.key])),
    [cards, active],
  )

  const toggle = (key: FilterKey) => {
    setActive((prev) => {
      const next = new Set(prev)
      if (next.has(key)) next.delete(key)
      else next.add(key)
      return next
    })
  }

  return (
    <section className="view">
      <header className="hero">
        <p className="kicker num">TOPIC · {slug}</p>
        <h1>{pickBi(title, lang) || t('地点与场馆', 'Places and venues')}</h1>
        <p className="lede">{pickBi(summary, lang)}</p>
      </header>

      <div className="section-head">
        <h2>{t('地点速览', 'At a glance')}</h2>
      </div>

      <div className="filters" role="group" aria-label={t('筛选', 'Filters')}>
        {FILTERS.filter(f => cards.some(c => c[f.key])).map((f) => (
          <button
            key={f.key}
            type="button"
            className={active.has(f.key) ? 'btn subtle pressed' : 'btn subtle'}
            aria-pressed={active.has(f.key)}
            onClick={() => toggle(f.key)}
          >
            {f.key === 'hasShoeRental' ? t('提供租赁', 'Rentals') : pickBi(f, lang)}
          </button>
        ))}
        <span className="muted small">
          {t('显示', 'Showing')} {visible.length}/{cards.length}
        </span>
      </div>

      <div className="cards-grid">
        {visible.map((g) => (
          <article className={g.recommended ? 'card rec' : 'card'} key={g.id}>
            <div className="card-head">
              <div>
                <h3>{g.name}</h3>
                <div className="muted small">{g.area}</div>
              </div>
              {g.recommended ? <span className="badge rec">{t('推荐首选', 'Recommended')}</span> : null}
            </div>
            <dl className="kv">
              <dt>{t('票价', 'Admission')}</dt>
              <dd><PriceChip info={g.entryPrice} evidence={evidence} /></dd>
              <dt>{t('租赁', 'Rental')}</dt>
              <dd>
                {g.rentalPrice ? <PriceChip info={g.rentalPrice} evidence={evidence} /> : <span className="muted">{t('未列出', 'Not listed')}</span>}
              </dd>
              <dt>{t('营业时间', 'Hours')}</dt>
              <dd>
                {g.hoursText || '—'}{' '}
                {evidence[g.hoursEvidenceId] && <button type="button" className="ev-btn" onClick={() => setDrawer(evidence[g.hoursEvidenceId])}>
                  {t('出处', 'Source')}
                </button>}
                {g.hoursStale ? <span className="badge stale">{t('待复核', 'Stale')}</span> : null}
              </dd>
              <dt>{t('交通', 'Transit')}</dt>
              <dd>{pickBi(g.transit, lang) || '—'}</dd>
            </dl>
            <ul className="highlights">
              {g.highlights.map((h, i) => <li key={i}>{pickBi(h, lang)}</li>)}
            </ul>
            {g.recommended && (g.recommendReason.zh || g.recommendReason.en) ? (
              <div className="note positive">{t('推荐理由：', 'Why pick: ')}{pickBi(g.recommendReason, lang)}</div>
            ) : null}
            {g.url && <div><a href={g.url} target="_blank" rel="noopener noreferrer">{t('官方页面', 'Official site')} ↗</a></div>}
          </article>
        ))}
      </div>

      {visible.length === 0 ? <p className="muted">{t('没有符合条件的地点，请放宽筛选。', 'No place matches all filters; try relaxing one.')}</p> : null}

      {drawer ? <EvidenceDrawer entry={drawer} onClose={() => setDrawer(null)} /> : null}
    </section>
  )
}
