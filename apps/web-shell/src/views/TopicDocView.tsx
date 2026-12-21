import { PriceChip, type EvidenceEntry, type PriceInfo } from '../components/Evidence'
import { pickBi, useLang } from '../i18n'

type Cell = PriceInfo & { text?: unknown }
type Row = { id: string; label: unknown; cells: Record<string, Cell> }
export type TopicBlock = {
  type: string
  props: { title?: unknown; columns?: { key: string; label: unknown }[]; rows?: Row[]; body?: unknown }
}

export function TopicDocView({ ir, blocks }: { ir: Record<string, unknown>; blocks: TopicBlock[] }) {
  const { lang, t } = useLang()
  const ledger = (ir.state as { _ledger?: { fares?: Record<string, PriceInfo>; evidence?: Record<string, EvidenceEntry> } })?._ledger
  const chip = (info: PriceInfo | undefined, key?: number) => (
    <PriceChip key={key} info={info ?? null} evidence={ledger?.evidence ?? {}} />
  )
  const inline = (value: unknown) => pickBi(value, lang).split(/:fare\[([a-zA-Z0-9_-]+)\]/g)
    .map((part, i) => i % 2 ? chip(ledger?.fares?.[part], i) : part)
  return (
    <section className="view">
      <header className="hero">
        <h1>{inline(ir.title)}</h1>
        <p className="lede">{inline(ir.summary)}</p>
      </header>
      {blocks.map(({ type, props }, i) => {
        if (type === 'MarkdownNote') return (
          <section className="card topic-note" key={i}>
            {props.title ? <h2>{inline(props.title)}</h2> : null}
            <div>{inline(props.body)}</div>
          </section>
        )
        if (type !== 'ComparisonTable') return null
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
                <tbody>{props.rows?.map(row => (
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
