import { useState } from 'react'
import { fmtCents } from '../evaluator'
import { pickBi, useLang } from '../i18n'
import type { EvidenceEntry } from '../fixtures'

export type { EvidenceEntry } from '../fixtures'

export interface PriceInfo {
  fareId?: string | null
  amountMinor?: number
  currency?: string
  evidenceId?: string | null
  stale?: boolean
  assumption?: boolean
  note?: unknown
}

export interface EvidenceProps {
  evidence: Record<string, EvidenceEntry>
}

/** Ledger price chip: exact cents + verification badge + source drawer link. */
export function PriceChip({ info, evidence }: { info: PriceInfo | null; evidence: Record<string, EvidenceEntry> }) {
  const { lang, t } = useLang()
  const [drawer, setDrawer] = useState<EvidenceEntry | null>(null)
  if (!info || typeof info.amountMinor !== 'number') return <span className="muted">—</span>
  const amount = <span className="num">{fmtCents(info.amountMinor, info.currency ?? 'EUR')}</span>
  if (info.assumption) {
    return (
      <>
        {amount} <span className="badge assumption" title={pickBi(info.note, lang) || undefined}>{t('未核估算', 'Unverified estimate')}</span>
      </>
    )
  }
  const ev = info.evidenceId ? evidence[info.evidenceId] : undefined
  let badge: React.ReactNode = null
  if (ev) {
    const needsReview = ev.stale || ev.counts_as_checked === false
    badge = (
      <>
        <span className={needsReview ? 'badge stale' : 'badge verified'}>{needsReview ? t('待复核', 'Stale') : t('已核', 'Verified')}</span>
        <button type="button" className="ev-btn" onClick={() => setDrawer(ev)}>{t('出处', 'Source')}</button>
      </>
    )
  } else if (info.stale) {
    badge = <span className="badge stale">{t('待复核', 'Stale')}</span>
  } else {
    badge = <span className="badge stale">{t('未附出处', 'Unverified')}</span>
  }
  return (
    <>
      {amount} {badge}
      {drawer ? <EvidenceDrawer entry={drawer} onClose={() => setDrawer(null)} /> : null}
    </>
  )
}

/** Fixed bottom-right evidence quote drawer (islands.py parity). */
export function EvidenceDrawer({ entry, onClose }: { entry: EvidenceEntry; onClose: () => void }) {
  const { t } = useLang()
  return (
    <aside className="drawer-panel" role="dialog" aria-label={t('证据出处', 'Evidence source')}>
      <div className="drawer-head">
        <strong>{entry.claim || entry.id}</strong>
        <button type="button" className="btn subtle" onClick={onClose}>{t('关闭', 'Close')}</button>
      </div>
      <blockquote>{entry.quote || '—'}</blockquote>
      <div className="muted small num">{entry.source}{entry.fetchedAt ? ` · ${entry.fetchedAt}` : ''}{entry.stale ? ' · STALE' : ''}</div>
      {entry.url ? (
        <p className="drawer-link"><a href={entry.url} target="_blank" rel="noopener noreferrer">{t('打开原始出处', 'Open official source')} ↗</a></p>
      ) : null}
    </aside>
  )
}
