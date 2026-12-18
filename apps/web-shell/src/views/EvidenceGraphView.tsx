import { useMemo, useState } from 'react'
import { useLang } from '../i18n'

interface GraphNode {
  id: string
  kind: 'requirement' | 'plan_item' | 'evidence' | 'pending'
  label: string
  quote?: string
  status?: string
  verified?: boolean
  subtype?: string
  url?: string
  consequence?: string
}

interface GraphEdge {
  source: string
  target: string
  relation: 'satisfies' | 'backed_by' | 'unverified_gap'
}

interface GraphData {
  nodes: GraphNode[]
  edges: GraphEdge[]
  summary?: Partial<{
    total_requirements: number
    satisfied_requirements: number
    verified_evidence: number
    open_gaps: number
    verified_ratio: number
  }> | null
}

function graphSummary({ nodes, summary }: GraphData) {
  const requirements = nodes.filter(n => n.kind === 'requirement')
  const plans = nodes.filter(n => n.kind === 'plan_item')
  const evidence = nodes.filter(n => n.kind === 'evidence')
  const verified = evidence.filter(n => n.verified === true).length
  const gaps = nodes.filter(n => n.kind === 'pending').length
  const denominator = plans.length || (evidence.length + gaps)
  const numerator = plans.length ? plans.filter(n => n.verified === true).length : verified
  const ratio = summary?.verified_ratio
  const count = (value: number | undefined, fallback: number) =>
    typeof value === 'number' && Number.isInteger(value) && value >= 0 ? value : fallback
  return {
    total_requirements: count(summary?.total_requirements, requirements.length),
    satisfied_requirements: count(summary?.satisfied_requirements, requirements.filter(n => n.status === 'satisfied').length),
    verified_evidence: count(summary?.verified_evidence, verified),
    open_gaps: count(summary?.open_gaps, gaps),
    verified_ratio: typeof ratio === 'number' && Number.isFinite(ratio) && ratio >= 0 && ratio <= 1
      ? ratio : denominator ? numerator / denominator : 1,
  }
}

export function EvidenceGraphView({ graph }: { graph: GraphData }) {
  const { t } = useLang()
  const [mode, setMode] = useState<'swimlane' | 'outline'>('swimlane')
  const [focus, setFocus] = useState<string | null>(null)

  const nodeById = useMemo(() => {
    const map: Record<string, GraphNode> = {}
    for (const n of graph.nodes) map[n.id] = n
    return map
  }, [graph.nodes])

  const adjacency = useMemo(() => {
    const adj: Record<string, Set<string>> = {}
    for (const e of graph.edges) {
      ;(adj[e.source] ??= new Set()).add(e.target)
      ;(adj[e.target] ??= new Set()).add(e.source)
    }
    return adj
  }, [graph.edges])

  const summary = useMemo(() => graphSummary(graph), [graph])
  const ratioPct = `${Math.round(summary.verified_ratio * 100)}%`

  const focusLinked = useMemo(() => {
    if (!focus) return new Set<string>()
    return new Set([focus, ...(adjacency[focus] ?? [])])
  }, [focus, adjacency])

  const nodeBadge = (n: GraphNode): { cls: string; text: string } => {
    if (n.kind === 'requirement') {
      return n.status === 'satisfied'
        ? { cls: 'verified', text: t('已满足', 'Met') }
        : { cls: 'gap', text: t('待安排', 'Open') }
    }
    if (n.kind === 'evidence') {
      return n.verified
        ? { cls: 'verified', text: t('已核', 'Verified') }
        : { cls: 'stale', text: t('待复核', 'Stale') }
    }
    if (n.kind === 'pending') return { cls: 'gap', text: t('待核缺口', 'Open gap') }
    return { cls: 'rec', text: t('行程项', 'Plan') }
  }

  const renderNode = (n: GraphNode) => {
    const badge = nodeBadge(n)
    const dimmed = focus !== null && !focusLinked.has(n.id)
    return (
      <button
        type="button"
        key={n.id}
        className={focus === n.id ? 'graph-node focused' : dimmed ? 'graph-node dimmed' : 'graph-node'}
        onClick={() => setFocus((prev) => (prev === n.id ? null : n.id))}
      >
        <span className="graph-node-head">
          <strong>{n.label}</strong>
          <span className={`badge ${badge.cls}`}>{badge.text}</span>
        </span>
        <span className="muted small num">{n.subtype ?? n.kind} · {n.id}</span>
        {n.kind === 'requirement' && n.quote ? <span className="muted small">“{n.quote}”</span> : null}
        {n.kind === 'pending' && n.consequence ? <span className="muted small">{n.consequence}</span> : null}
        {n.kind === 'evidence' && n.url ? <span className="muted small">{n.url}</span> : null}
      </button>
    )
  }

  const column = (kind: GraphNode['kind'], zhTitle: string, enTitle: string) => {
    const items = graph.nodes.filter((n) => n.kind === kind)
    return (
      <div className="graph-col" key={kind}>
        <h3>{t(zhTitle, enTitle)}</h3>
        {items.length === 0 ? <p className="muted small">{t('暂无条目', 'None')}</p> : null}
        {items.map(renderNode)}
      </div>
    )
  }

  const outlineTree = () => {
    const reqs = graph.nodes.filter((n) => n.kind === 'requirement')
    const pendings = graph.nodes.filter((n) => n.kind === 'pending')
    const plansBy = (id: string) =>
      [...(adjacency[id] ?? [])].map((nid) => nodeById[nid]).filter((n) => n && n.kind === 'plan_item')
    const evidenceBy = (id: string) =>
      [...(adjacency[id] ?? [])].map((nid) => nodeById[nid]).filter((n) => n && (n.kind === 'evidence' || n.kind === 'pending'))
    return (
      <div className="graph-outline">
        {reqs.map((req) => {
          const badge = nodeBadge(req)
          const plans = plansBy(req.id)
          return (
            <details key={req.id} className="outline-branch" open>
              <summary>
                <span>
                  {req.label} <span className="muted small num">· {req.id}</span>
                </span>
                <span className={`badge ${badge.cls}`}>{badge.text}</span>
              </summary>
              <ul className="outline-list">
                {plans.length === 0 ? <li className="muted small">{t('尚无绑定行程项', 'No linked plan items yet')}</li> : null}
                {plans.map((pl) => (
                  <li key={pl.id}>
                    <span><strong>{pl.label}</strong></span>
                    <span>
                      {evidenceBy(pl.id).map((ev) => {
                        const eb = nodeBadge(ev)
                        return <span key={ev.id} className={`badge ${eb.cls}`}>{ev.label}</span>
                      })}
                    </span>
                  </li>
                ))}
              </ul>
            </details>
          )
        })}
        {pendings.length > 0 ? (
          <details className="outline-branch" open>
            <summary>
              <span>{t(`全部待核缺口汇总 (${pendings.length})`, `All Open Verification Gaps (${pendings.length})`)}</span>
              <span className="badge gap">{t('待核', 'Open')}</span>
            </summary>
            <ul className="outline-list">
              {pendings.map((p) => (
                <li key={p.id}>
                  <span>{p.label}</span>
                  <span className="badge gap">{t('待核缺口', 'Open gap')}</span>
                </li>
              ))}
            </ul>
          </details>
        ) : null}
      </div>
    )
  }

  return (
    <section className="view">
      <header className="hero">
        <p className="kicker num">GRAPH · evidence-graph</p>
        <h1>{t('需求与证据知识图谱', 'Requirements & Evidence Graph')}</h1>
        <p className="lede">
          {t(
            '直观查看每条个人要求是否已落实、每笔价格的官方出处与未核缺口；点击任意需求卡片高亮关联链。AI 中间比价草稿与原始提示词默认隐藏。',
            'Trace how each requirement maps to scheduled items, official sources and open gaps; click a requirement to highlight its chain. AI comparison drafts stay hidden.',
          )}
        </p>
      </header>

      <div className="section-head">
        <h2>{t('需求满足 · 证据出处 · 未核缺口', 'Requirements · Evidence · Open Gaps')}</h2>
        <span className="badge verified">{t('已隐藏 AI 中间比价草稿', 'AI scratch hidden')}</span>
      </div>

      <div className="kpi-grid">
        <div className="kpi"><strong className="num">{summary.satisfied_requirements}/{summary.total_requirements}</strong><span>{t('需求已满足', 'Requirements met')}</span></div>
        <div className="kpi"><strong className="num">{ratioPct}</strong><span>{t('行程已核比例', 'Verified ratio')}</span></div>
        <div className="kpi"><strong className="num">{summary.verified_evidence}</strong><span>{t('已核官方出处', 'Verified sources')}</span></div>
        <div className="kpi"><strong className="num">{summary.open_gaps}</strong><span>{t('待核缺口', 'Open gaps')}</span></div>
      </div>

      <div className="filters" role="group" aria-label={t('视图切换', 'View mode')}>
        <button type="button" className={mode === 'swimlane' ? 'btn subtle pressed' : 'btn subtle'} aria-pressed={mode === 'swimlane'} onClick={() => setMode('swimlane')}>
          {t('模式甲：三列溯源泳道', 'Mode A: swimlane trace')}
        </button>
        <button type="button" className={mode === 'outline' ? 'btn subtle pressed' : 'btn subtle'} aria-pressed={mode === 'outline'} onClick={() => setMode('outline')}>
          {t('模式乙：折叠大纲树', 'Mode B: outline tree')}
        </button>
        {focus ? (
          <button type="button" className="btn subtle" onClick={() => setFocus(null)}>
            {t('清除高亮', 'Clear highlight')}
          </button>
        ) : null}
      </div>

      {mode === 'swimlane' ? (
        <div className="graph-cols">
          {column('requirement', '需求记录与决定', 'Requirements & Decisions')}
          {column('plan_item', '行程安排条目', 'Plan Items')}
          {column('evidence', '已核证据出处', 'Verified Evidence')}
          {column('pending', '未核缺口', 'Unverified Gaps')}
        </div>
      ) : (
        outlineTree()
      )}
    </section>
  )
}
