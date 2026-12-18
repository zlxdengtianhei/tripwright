import { useMemo, useState } from 'react'
import { pickBi, useLang } from '../i18n'
import { PriceChip, EvidenceDrawer, type EvidenceEntry } from '../components/Evidence'
import type { GymCard } from '../fixtures'

type FilterKey = 'metroDirect' | 'hasShoeRental' | 'beginnerFriendly'

const FILTERS: Array<{ key: FilterKey; zh: string; en: string }> = [
  { key: 'metroDirect', zh: '地铁直达', en: 'Direct metro' },
  { key: 'hasShoeRental', zh: '含租鞋', en: 'Shoe rental' },
  { key: 'beginnerFriendly', zh: '初学友好', en: 'Beginner friendly' },
]

export function BoulderingView({ cards, evidence }: { cards: GymCard[]; evidence: Record<string, EvidenceEntry> }) {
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
        <p className="kicker num">TOPIC · vienna-bouldering</p>
        <h1>{lang === 'zh' ? '维也纳抱石攀岩馆专题' : 'Vienna Bouldering Gyms'}</h1>
        <p className="lede">
          {lang === 'zh'
            ? '结合规划中多次提到的抱石兴趣，汇总三家虚构示例岩馆的已核票价、租鞋费、营业时间与地铁可达性，票价全走真账本。'
            : 'Curated comparison of three fictional showcase gyms with verified ledger fares, hours and transit access.'}
        </p>
      </header>

      <div className="section-head">
        <h2>{t('三家抱石馆核心速览与推荐', 'Three Gyms at a Glance')}</h2>
      </div>

      <div className="filters" role="group" aria-label={t('筛选', 'Filters')}>
        {FILTERS.map((f) => (
          <button
            key={f.key}
            type="button"
            className={active.has(f.key) ? 'btn subtle pressed' : 'btn subtle'}
            aria-pressed={active.has(f.key)}
            onClick={() => toggle(f.key)}
          >
            {lang === 'zh' ? f.zh : f.en}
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
              <dt>{t('单次票', 'Day pass')}</dt>
              <dd><PriceChip info={g.entryPrice} evidence={evidence} /></dd>
              <dt>{t('租鞋', 'Shoe rental')}</dt>
              <dd>
                {g.rentalPrice ? <PriceChip info={g.rentalPrice} evidence={evidence} /> : <span className="muted">{t('不提供', 'Not offered')}</span>}
              </dd>
              <dt>{t('营业时间', 'Hours')}</dt>
              <dd>
                {g.hoursText}{' '}
                <button type="button" className="ev-btn" onClick={() => setDrawer(evidence[g.hoursEvidenceId])}>
                  {t('出处', 'Source')}
                </button>
                {g.hoursStale ? <span className="badge stale">{t('待复核', 'Stale')}</span> : null}
              </dd>
              <dt>{t('交通', 'Transit')}</dt>
              <dd>{pickBi(g.transit, lang)}</dd>
            </dl>
            <ul className="highlights">
              {g.highlights.map((h, i) => <li key={i}>{pickBi(h, lang)}</li>)}
            </ul>
            {g.recommended && (g.recommendReason.zh || g.recommendReason.en) ? (
              <div className="note positive">{t('推荐理由：', 'Why pick: ')}{pickBi(g.recommendReason, lang)}</div>
            ) : null}
            <div><a href={g.url} target="_blank" rel="noopener noreferrer">{t('官方页面', 'Official site')} ↗</a></div>
          </article>
        ))}
      </div>

      {visible.length === 0 ? <p className="muted">{t('没有岩馆同时满足全部筛选条件，试试放宽一项。', 'No gym matches all filters; try relaxing one.')}</p> : null}

      {drawer ? <EvidenceDrawer entry={drawer} onClose={() => setDrawer(null)} /> : null}
    </section>
  )
}
