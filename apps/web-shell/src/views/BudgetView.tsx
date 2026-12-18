import { useEffect, useMemo, useState } from 'react'
import { evaluateCanvas, fmtCents } from '../evaluator'
import { pickBi, useLang } from '../i18n'
import { PriceChip, type EvidenceEntry } from '../components/Evidence'

interface Scenario {
  id: string
  label: { zh?: string; en?: string }
  formulaRef: string
  currency: string
  defaultTotalMinor: number
  badge?: { zh?: string; en?: string }
  fareIds?: string[]
  breakdown: Array<{
    label: { zh?: string; en?: string }
    fareId?: string | null
    formulaRef?: string | null
    amountMinor?: number
    currency?: string
    assumption?: boolean
    note?: unknown
    evidenceId?: string | null
    stale?: boolean
  }>
}

interface DayOption {
  id: string
  label: { zh?: string; en?: string }
  fareId?: string
  amountMinor?: number
  currency?: string
}

interface DayOverride {
  day: string
  label: { zh?: string; en?: string }
  controlKey: string
  defaultOption: string
  options: DayOption[]
}

interface ControlSpec {
  key: string
  label: { zh?: string; en?: string }
  type: string
  default: number
  min?: number | null
  max?: number | null
  step?: number | null
  unit?: { zh?: string; en?: string } | string | null
}

export function BudgetView({ ir, tripId }: { ir: Record<string, unknown>; tripId: string }) {
  const { lang, t } = useLang()
  const state = (ir.state ?? {}) as Record<string, any>
  const controls = state.controls ?? {}
  const defaults: Record<string, unknown> = controls.defaults ?? {}
  const specs: ControlSpec[] = controls.specs ?? []
  const dayOverrides: DayOverride[] = controls.dayOverrides ?? []
  const fares: Record<string, any> = state._ledger?.fares ?? {}
  const evidence: Record<string, EvidenceEntry> = state._ledger?.evidence ?? {}
  const elements = (ir.elements ?? {}) as Record<string, any>
  const rootEl = elements[typeof ir.root === 'string' ? ir.root : 'root'] ?? {}
  const workbench = (elements[(rootEl.children ?? [])[0]] ?? { props: {} }).props as {
    title?: { zh?: string; en?: string }
    currency?: string
    scenarios?: Scenario[]
    winnerMode?: string
  }
  const scenarios = workbench.scenarios ?? []
  const currency = workbench.currency ?? 'EUR'
  const storageKey = `tw:island:${tripId}:${ir.slug ?? 'budget'}:v1`

  const [current, setCurrent] = useState<Record<string, unknown>>(() => ({ ...defaults }))

  // Restore locally persisted overrides once (defaults merged with saved state).
  useEffect(() => {
    let next: Record<string, unknown> | null = null
    try {
      const saved = window.localStorage.getItem(storageKey)
      if (saved) {
        const parsed = JSON.parse(saved) as Record<string, unknown> | null
        if (parsed && typeof parsed === 'object') {
          next = { ...defaults }
          for (const k of Object.keys(defaults)) if (k in parsed) next[k] = parsed[k]
        }
      }
    } catch { /* ignore corrupt local state */ }
    if (next) setCurrent(next)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [storageKey])

  const persist = (next: Record<string, unknown>) => {
    setCurrent(next)
    try {
      window.localStorage.setItem(storageKey, JSON.stringify(next))
    } catch { /* storage may be unavailable */ }
  }

  const evaluation = useMemo(() => evaluateCanvas(ir as any, current), [ir, current])
  const results = evaluation.results
  const errors = evaluation.errors

  const anyModified = Object.keys(defaults).some((k) => String(current[k]) !== String(defaults[k]))
  const resetAll = () => {
    try {
      window.localStorage.removeItem(storageKey)
    } catch { /* ignore */ }
    setCurrent({ ...defaults })
  }

  // Live winner across scenario cards (0-network, pure integer recompute).
  const ranked = useMemo(() => {
    const scored = scenarios.map((sc) => ({ sc, val: results[sc.formulaRef] ?? sc.defaultTotalMinor }))
    scored.sort((a, b) => (workbench.winnerMode === 'highest' ? b.val - a.val : a.val - b.val))
    return scored
  }, [scenarios, results, workbench.winnerMode])
  const best = ranked[0]
  const second = ranked[1]
  const delta = best && second ? Math.abs(second.val - best.val) : 0

  const containsAssumption = ir.containsAssumption === true

  return (
    <section className="view">
      <header className="hero">
        <p className="kicker num">{String(ir.kind ?? 'module').toUpperCase()} · {String(ir.slug ?? '')}</p>
        <h1>{pickBi(ir.title, lang)}</h1>
        <p className="lede">{pickBi(ir.summary, lang)}</p>
      </header>

      {containsAssumption ? (
        <div className="banner warn">
          <span>
            <span className="badge assumption">{t('含未核估算', 'Contains estimates')}</span>{' '}
            {t('标有「未核估算」的条目无官网出处，请在出行前核实。', 'Items marked "Unverified estimate" have no official source; confirm before booking.')}
          </span>
        </div>
      ) : null}

      <div className="section-head">
        <h2>{pickBi(workbench.title, lang)}</h2>
        <div className="reset-bar">
          {anyModified ? <span className="badge modified">{t('含自定义修改', 'Custom overrides active')}</span> : null}
          <button type="button" className="btn subtle" disabled={!anyModified} onClick={resetAll}>
            {t('一键恢复默认', 'Reset defaults')}
          </button>
        </div>
      </div>

      {best && second ? (
        <div className="banner">
          <div>
            <strong>{t('当前较优方案', 'Current best option')}: </strong>
            <span>{pickBi(best.sc.label, lang)}（{fmtCents(best.val, currency)}）</span>
          </div>
          <div className="num">{t('差价节省', 'Savings delta')}: <strong>{fmtCents(delta, currency)}</strong></div>
        </div>
      ) : null}

      <div className="controls-grid">
        {specs.map((ctrl) => {
          const min = ctrl.min ?? 0
          const max = ctrl.max ?? 20
          const step = ctrl.step ?? 1
          const val = Number(current[ctrl.key] ?? ctrl.default ?? 0)
          const unit = pickBi(ctrl.unit, lang)
          return (
            <div className="ctrl-card" key={ctrl.key}>
              <div className="ctrl-lbl">
                <span>{pickBi(ctrl.label, lang)}</span>
                <span className="num">{val}{unit ? ` ${unit}` : ''}</span>
              </div>
              <div className="stepper">
                <button
                  type="button" className="btn subtle" aria-label={t('减少', 'Decrease')}
                  onClick={() => persist({ ...current, [ctrl.key]: Math.max(min, val - step) })}
                >−</button>
                <input
                  type="range" min={min} max={max} step={step} value={val}
                  aria-label={pickBi(ctrl.label, lang)}
                  onChange={(e) => persist({ ...current, [ctrl.key]: Number(e.target.value) })}
                />
                <button
                  type="button" className="btn subtle" aria-label={t('增加', 'Increase')}
                  onClick={() => persist({ ...current, [ctrl.key]: Math.min(max, val + step) })}
                >＋</button>
              </div>
            </div>
          )
        })}
      </div>

      <div className="days-box">
        <div className="days-head">
          <strong>{t('按天独立改雪场（修改自动保存在本机，可单天改回）', 'Per-day resort switching (saved locally, per-day reset)')}</strong>
        </div>
        {dayOverrides.map((d) => {
          const modified = String(current[d.controlKey]) !== String(d.defaultOption)
          return (
            <div className={modified ? 'day-row modified' : 'day-row'} key={d.controlKey}>
              <div className="day-meta">
                <span className="num">{d.day}</span>
                <strong>{pickBi(d.label, lang)}</strong>
                {modified ? <span className="badge modified">{t('已改', 'Modified')}</span> : null}
              </div>
              <div className="day-opts">
                {d.options.map((opt) => (
                  <button
                    key={opt.id}
                    type="button"
                    className={String(current[d.controlKey]) === String(opt.id) ? 'btn subtle pressed' : 'btn subtle'}
                    aria-pressed={String(current[d.controlKey]) === String(opt.id)}
                    onClick={() => persist({ ...current, [d.controlKey]: opt.id })}
                  >
                    {pickBi(opt.label, lang)}{' '}
                    <span className="num">({fmtCents(opt.amountMinor ?? 0, opt.currency ?? currency)})</span>
                  </button>
                ))}
                {modified ? (
                  <button type="button" className="btn subtle" onClick={() => persist({ ...current, [d.controlKey]: d.defaultOption })}>
                    {t('单天改回', 'Reset day')}
                  </button>
                ) : null}
              </div>
            </div>
          )
        })}
      </div>

      <div className="cards-grid">
        {ranked.map(({ sc, val }, idx) => (
          <article className={best && idx === 0 ? 'card winner' : 'card'} key={sc.id}>
            <div className="card-head">
              <h3>{pickBi(sc.label, lang)}</h3>
              {sc.badge ? <span className="badge rec">{pickBi(sc.badge, lang)}</span> : null}
            </div>
            <div className="total num">
              {errors[sc.formulaRef] ? '—' : fmtCents(val, sc.currency ?? currency)}
            </div>
            <ul className="breakdown">
              {sc.breakdown.map((line, i) => (
                <li key={i}>
                  <span>{pickBi(line.label, lang)}</span>
                  <span>
                    {line.formulaRef ? (
                      errors[line.formulaRef] ? <span className="muted">—</span> : (
                        <>
                          <span className="num">{fmtCents(results[line.formulaRef] ?? 0, line.currency ?? sc.currency ?? currency)}</span>
                          {line.assumption && <span className="badge assumption">{t('未核估算', 'Estimate')}</span>}
                        </>
                      )
                    ) : (
                      <PriceChip
                        info={{
                          fareId: line.fareId ?? null,
                          amountMinor: line.amountMinor,
                          currency: line.currency ?? sc.currency,
                          evidenceId: fares[line.fareId ?? '']?.evidenceId ?? line.evidenceId ?? null,
                          stale: line.stale ?? fares[line.fareId ?? '']?.stale ?? false,
                          assumption: line.assumption,
                          note: line.note,
                        }}
                        evidence={evidence}
                      />
                    )}
                  </span>
                </li>
              ))}
            </ul>
          </article>
        ))}
      </div>
    </section>
  )
}
