import { useEffect, useState } from 'react'
import { useLang } from '../i18n'
import { copyText } from '../hostAdapter'
import { bridgePack, bridgeIngest, bridgePending, bridgeReview, type ApiResult, type BridgeApplied, type BridgePending } from '../api'

export function BridgeView({ tripId }: { tripId?: string } = {}) {
  const { lang, t } = useLang()
  const [question, setQuestion] = useState('')
  const [promptText, setPromptText] = useState('')
  const [charCount, setCharCount] = useState(0)
  const [packSource, setPackSource] = useState<'live' | 'demo' | null>(null)
  const [packing, setPacking] = useState(false)
  const [packBlocked, setPackBlocked] = useState(false)
  const [packError, setPackError] = useState<string | null>(null)
  const [copied, setCopied] = useState(false)
  const [replyText, setReplyText] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [notice, setNotice] = useState<{ kind: 'ok' | 'warn' | 'err'; text: string } | null>(null)
  const [pending, setPending] = useState<BridgePending[]>([])
  const [ingestSource, setIngestSource] = useState<'live' | 'demo' | null>(null)

  const [queueError, setQueueError] = useState<string | null>(null)
  const [reload, setReload] = useState(0)

  function errorMessage(res: ApiResult<unknown>) {
    if (tripId && res.errorKind === 'network') return t('没有网络，请再试一次。', 'You are offline. Please try again.')
    if (res.errorKind === 'server') return t('没有成功：', 'That did not work: ') + res.error
    if (res.errorKind === 'privacy') return t('里面有私密信息，去掉以后再试。', 'It holds private details. Remove them and try again.')
    return null
  }

  useEffect(() => {
    let active = true
    const refresh = () => setReload(n => n + 1)
    window.addEventListener('online', refresh)
    void bridgePending(tripId).then(res => {
      if (!active) return
      setQueueError(res.errorKind === 'network'
        ? t('现在没有网络，读不到之前贴回来的回答。', 'You are offline, so earlier answers cannot be loaded.')
        : errorMessage(res))
      if (!res.errorKind) setPending(prev => [
        ...prev, ...res.data.filter(item => item.status === 'pending_review' && !prev.some(p => p.id === item.id)),
      ])
    })
    return () => {
      active = false
      window.removeEventListener('online', refresh)
    }
  }, [reload, tripId])

  const generatePack = async () => {
    setPacking(true)
    setPromptText('')
    setCopied(false)
    setPackError(null)
    setPackBlocked(false)
    setPackSource(null)
    const res = await bridgePack(question, tripId, lang)
    setPacking(false)
    setPackSource(res.source)
    if (res.source === 'live' && !res.errorKind && queueError) setReload(n => n + 1)
    setPackBlocked(Boolean(res.data.blocked))
    setPackError(res.data.blocked
      ? t('没有生成：你写的内容里有私密信息。去掉以后再试。', 'Nothing was prepared: your text holds private details. Remove them and try again.')
      : errorMessage(res))
    setPromptText(res.data.promptText)
    setCharCount(res.data.charCount)
  }

  const doCopy = async () => {
    const okFlag = await copyText(promptText)
    setCopied(okFlag)
    if (!okFlag) setNotice({ kind: 'err', text: t('复制失败：请手动选中文本复制。', 'Copy failed: select the text manually.') })
  }

  const doIngest = async () => {
    if (!replyText.trim()) {
      setNotice({ kind: 'warn', text: t('请先贴上回答。', 'Paste the answer first.') })
      return
    }
    setSubmitting(true)
    setNotice(null)
    const res = await bridgeIngest(replyText, tripId)
    const draft = res.data
    setIngestSource(draft?.status === 'pending_review' ? res.source : null)
    if (!draft) {
      setNotice({ kind: 'err', text: errorMessage(res) ?? t('未能提交。', 'Submission failed.') })
    } else if (draft.status === 'blocked_privacy') {
      setNotice({
        kind: 'err',
        text: t('没有收下：里面有私密信息。去掉以后再提交。', 'Not accepted: it holds private details. Remove them and submit again.'),
      })
    } else {
      setPending(prev => [draft, ...prev.filter(p => p.id !== draft.id)])
      if (res.source === 'live' && queueError) setReload(n => n + 1)
      setNotice({
        kind: 'ok',
        text:
          res.source === 'live'
            ? t('收到了，请在下面逐条决定。', 'Received. Decide on each suggestion below.')
            : t('现在没有网络，只留在这一页，刷新后会消失。', 'You are offline. This stays on this page only and is lost on refresh.'),
      })
      setReplyText('')
    }
    setSubmitting(false)
  }

  function adopted(applied: BridgeApplied | null) {
    if (!applied) return t('已标为采纳。这里只能看，行程没有变。', 'Marked as accepted. This copy is read-only, so the trip did not change.')
    const saved = applied.version
      ? t(`已经存进行程（第 ${applied.version} 版）。`, `Saved to the trip (version ${applied.version}).`)
      : t('已经记进行程。', 'Recorded in the trip.')
    if (!applied.left_to_plan.length) return saved
    return saved + t(
      `其中 ${applied.left_to_plan.length} 条想改日程，先记成了要求，每天的安排还没有动。回到行程页或在连好的 AI 应用里说一句，再让它改。`,
      ` ${applied.left_to_plan.length} of them would change the schedule. They are kept as requests and the days are unchanged so far: ask for the change on the trip page or in your connected AI app.`,
    )
  }

  const doReview = async (id: string, action: 'accept' | 'reject') => {
    let applied: BridgeApplied | null = null
    if (!id.startsWith('local-')) {
      const result = await bridgeReview(id, action, tripId)
      if (!result.data) {
        setNotice({ kind: 'err', text: errorMessage(result) ?? t('没有网络，这个决定还没有存下。请再试一次。', 'You are offline and the decision was not saved. Please try again.') })
        return
      }
      applied = result.data.applied
    }
    setPending((prev) => prev.filter((p) => p.id !== id))
    setNotice({
      kind: 'ok',
      text: action === 'accept' ? adopted(applied) : t('没有采用。', 'Rejected.'),
    })
  }

  return (
    <section className="view">
      <header className="hero">
        <h1>{t('问别的 AI', 'Ask another AI')}</h1>
        <p className="lede">
          {t(
            '有些 AI 应用不能直接连接。把行程的要点复制过去问，再把回答贴回来，逐条决定要不要。复制的内容里不含密码、卡号和订单号。',
            'Some AI apps cannot connect directly. Copy the main points of the trip, ask there, then paste the answer back and decide on each suggestion. Passwords, card numbers and order numbers are not in the copied text.',
          )}
        </p>
      </header>

      <div className="section-head">
        <h2>{t('1. 复制行程要点', '1. Copy the main points')}</h2>
        {packBlocked ? (
          <span className="badge stale">{t('含私密信息', 'Private details found')}</span>
        ) : packError ? (
          <span className="badge stale">{t('没有成功', 'Failed')}</span>
        ) : packSource ? (
          <span className={packSource === 'live' ? 'badge verified' : 'badge assumption'}>
            {packSource === 'live' ? t('已生成', 'Ready') : t('离线示例', 'Offline example')}
          </span>
        ) : null}
      </div>
      <div className="bridge-box">
        <textarea
          rows={2}
          placeholder={t('这次想问什么（可不填）', 'Your question (optional)')}
          value={question}
          onChange={(e) => setQuestion(e.target.value)}
        />
        <div className="bridge-actions">
          <button type="button" className="btn" disabled={packing} onClick={generatePack}>{t('生成要点', 'Prepare the text')}</button>
        </div>
        {packError ? <div role="alert" className="note err">{packError}</div> : null}
        {promptText && !packBlocked ? (
          <>
            <pre className="prompt-preview">{promptText}</pre>
            <div className="bridge-actions">
              <button type="button" className="btn" onClick={doCopy}>
                {copied ? t('已复制', 'Copied') : t('复制', 'Copy')}
              </button>
              <span className="muted small">{charCount} {t('字，已查过私密信息', 'characters, checked for private details')}</span>
            </div>
          </>
        ) : null}
      </div>

      <div className="section-head">
        <h2>{t('2. 贴回它的回答', '2. Paste the answer back')}</h2>
        {ingestSource ? (
          <span className={ingestSource === 'live' ? 'badge verified' : 'badge assumption'}>
            {ingestSource === 'live' ? t('已收到', 'Received') : t('离线示例', 'Offline example')}
          </span>
        ) : null}
      </div>
      <div className="bridge-box">
        <textarea
          rows={6}
          placeholder={t('把整段回答贴在这里', 'Paste the whole answer here')}
          value={replyText}
          onChange={(e) => setReplyText(e.target.value)}
        />
        <div className="bridge-actions">
          <button type="button" className="btn" disabled={submitting} onClick={doIngest}>
            {submitting ? t('正在提交…', 'Submitting…') : t('提交', 'Submit')}
          </button>
        </div>
        {notice ? <div role={notice.kind === 'err' ? 'alert' : 'status'} className={notice.kind === 'ok' ? 'note positive' : notice.kind === 'warn' ? 'note warning' : 'note err'}>{notice.text}</div> : null}
      </div>

      <div className="section-head">
        <h2>{t('3. 逐条决定', '3. Decide on each one')}</h2>
      </div>
      <p className="muted small">
        {t(
          '采纳后，要求、想去的地方和要核实的事会存进这趟行程。想改日程的建议先记成要求，不会自动改每天的安排。',
          'Accepting saves requests, places to see and things to check to this trip. Suggestions that change the schedule are kept as requests; they do not change the days by themselves.',
        )}
      </p>
      {queueError && (
        <div role="alert" className="note err">
          {queueError}{' '}
          <button type="button" className="btn subtle" onClick={() => setReload(n => n + 1)}>
            {t('重试', 'Try again')}
          </button>
        </div>
      )}
      {pending.length === 0 ? (
        !queueError && <p className="muted">{t('还没有要决定的。', 'Nothing to decide yet.')}</p>
      ) : (
        <div className="pending-list">
          {pending.map((p) => (
            <article className={p.status === 'blocked_privacy' ? 'card blocked' : 'card'} key={p.id}>
              <div className="card-head">
                <div>
                  <strong>{p.summary}</strong>
                  <div className="muted small num">{p.createdAt}</div>
                </div>
                <span className={p.status === 'blocked_privacy' ? 'badge stale' : 'badge rec'}>
                  {p.id.startsWith('local-') ? t('离线示例', 'Offline example') : t('等你决定', 'Your call')}
                </span>
              </div>
              {p.warnings?.length > 0 ? (
                <ul className="highlights">
                  {p.warnings.map((w, i) => <li key={i}>{w}</li>)}
                </ul>
              ) : null}
              <ul className="breakdown">
                {p.items.map((item, i) => (
                  <li key={i}>
                    <span>{item.summary}{item.day ? `（${item.day}）` : ''}</span>
                  </li>
                ))}
              </ul>
              <div className="bridge-actions">
                <button type="button" className="btn" onClick={() => doReview(p.id, 'accept')}>{t('采纳', 'Accept')}</button>
                <button type="button" className="btn subtle" onClick={() => doReview(p.id, 'reject')}>{t('不要', 'Reject')}</button>
              </div>
            </article>
          ))}
        </div>
      )}
    </section>
  )
}
