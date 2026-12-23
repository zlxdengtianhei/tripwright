import { PriceChip, type EvidenceEntry, type PriceInfo } from '../components/Evidence'
import { pickBi, useLang } from '../i18n'

type Cell = PriceInfo & { text?: unknown }
type Row = { id: string; label: unknown; cells: Record<string, Cell> }
type Table = { title?: unknown; columns?: { key: string; label: unknown }[]; rows?: Row[] }
type Matrix = {
  title?: unknown
  criteria: { key: string; label: unknown; weight: number }[]
  options: { id: string; label: unknown; scores: Record<string, number>; weightedScore: number; summary?: unknown }[]
}
export type TopicBlock = { type: string; props: Table & { body?: unknown } }

function matrixTable({ title, criteria, options }: Matrix): Table {
  return {
    title,
    columns: [
      ...criteria.map(({ key, label }) => ({ key, label })),
      { key: '_total', label: { zh: '加权总分', en: 'Weighted total' } },
      { key: '_why', label: { zh: '说明', en: 'Notes' } },
    ],
    rows: options.map(({ id, label, scores, weightedScore, summary }) => ({
      id, label,
      cells: {
        ...Object.fromEntries(criteria.map(({ key }) => [key, { text: String(scores[key] ?? '—') }])),
        _total: { text: String(weightedScore) }, _why: { text: summary },
      },
    })),
  }
}

/** Every sentence a block carries. The compiler gives each text a reader sees in two languages, and nothing else. */
function sentences(value: unknown): unknown[] {
  if (!value || typeof value !== 'object') return []
  if ('zh' in value || 'en' in value) return [value]
  return Object.values(value).flatMap(sentences)
}

/** `heading` is off when these blocks follow another view of the same page. */
export function TopicDocView({ ir, blocks, heading = true }: { ir: Record<string, unknown>; blocks: TopicBlock[]; heading?: boolean }) {
  const { lang, t } = useLang()
  const ledger = (ir.state as { _ledger?: { fares?: Record<string, PriceInfo>; evidence?: Record<string, EvidenceEntry> } })?._ledger
  const chip = (info: PriceInfo | undefined, key?: number) => (
    <PriceChip key={key} info={info ?? null} evidence={ledger?.evidence ?? {}} />
  )
  const inline = (value: unknown) => pickBi(value, lang).split(/:fare\[([a-zA-Z0-9_-]+)\]/g)
    .map((part, i) => i % 2 ? chip(ledger?.fares?.[part], i) : part)
  return (
    <section className="view">
      {heading ? <header className="hero">
        <h1>{inline(ir.title)}</h1>
        <p className="lede">{inline(ir.summary)}</p>
      </header> : null}
      {blocks.map((block, i) => {
        const { type } = block
        const props = type === 'DecisionMatrix' ? matrixTable(block.props as unknown as Matrix) as TopicBlock['props'] : block.props
        if (type === 'MarkdownNote') return (
          <section className="card topic-note" key={i}>
            {props.title ? <h2>{inline(props.title)}</h2> : null}
            <div>{inline(props.body)}</div>
          </section>
        )
        if (!props.columns || !props.rows) return (
          <section className="card topic-note" key={i}>
            <p className="muted">{t('这一块在这里只能显示文字：', 'This part can only be shown as text here:')}</p>
            {sentences(props).map((text, n) => <p key={n}>{inline(text)}</p>)}
          </section>
        )
        const columns = props.columns ?? []
        return (
          <section key={i}>
            <h2>{inline(props.title)}</h2>
            <div className="topic-scroll">
              <table className="topic-table">
                <thead><tr>
                  <th scope="col">{t('项目', 'Item')}</th>
                  {columns.map(col => <th scope="col" key={col.key}>{inline(col.label)}</th>)}
                </tr></thead>
                <tbody>{props.rows.map(row => (
                  <tr key={row.id}>
                    <th scope="row">{inline(row.label)}</th>
                    {columns.map(col => {
                      const cell = row.cells[col.key]
                      return <td key={col.key} data-label={pickBi(col.label, lang)}>{cell?.amountMinor != null ? chip(cell) : inline(cell?.text)}</td>
                    })}
                  </tr>
                ))}</tbody>
              </table>
            </div>
          </section>
        )
      })}
    </section>
  )
}
