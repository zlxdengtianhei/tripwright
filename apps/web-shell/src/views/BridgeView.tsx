import { useEffect, useState } from 'react'
import { useLang } from '../i18n'
import { copyText } from '../hostAdapter'
import { bridgePack, bridgeIngest, bridgePending, bridgeReview, type ApiResult, type BridgePending } from '../api'

export function BridgeView({ tripId }: { tripId?: string } = {}) {
  const { t } = useLang()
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
    if (tripId && res.errorKind === 'network') return t('网络不可达，请重试。', 'Network unavailable. Please retry.')
    if (res.errorKind === 'server') return t('服务端返回 ', 'Server returned ') + res.error
    if (res.errorKind === 'privacy') return t('隐私拦截，请移除敏感信息后重试。', 'Privacy block. Remove sensitive information and retry.')
    return null
  }

  useEffect(() => {
    let active = true
    const refresh = () => setReload(n => n + 1)
    window.addEventListener('online', refresh)
    void bridgePending(tripId).then(res => {
      if (!active) return
      setQueueError(res.errorKind === 'network'
        ? t('网络不可达，离线演示期间无法加载云端待审项。', 'Offline demo. Cloud drafts are unavailable.')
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
    const res = await bridgePack(question, tripId)
    setPacking(false)
    setPackSource(res.source)
    if (res.source === 'live' && !res.errorKind && queueError) setReload(n => n + 1)
    setPackBlocked(Boolean(res.data.blocked))
    setPackError(res.data.blocked
      ? t('隐私拦截，未生成可复制文本。请移除敏感信息后重试。', 'Privacy block. No text generated. Remove sensitive information and retry.')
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
      setNotice({ kind: 'warn', text: t('请先粘贴外部 AI 的回复文本。', 'Paste the external AI reply first.') })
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
        text: t('该回复被隐私安全闸拦截：未发现可入队内容，请去掉个人敏感信息后重试。', 'Blocked by privacy gate: no content queued; remove personal data and retry.'),
      })
    } else {
      setPending(prev => [draft, ...prev.filter(p => p.id !== draft.id)])
      if (res.source === 'live' && queueError) setReload(n => n + 1)
      setNotice({
        kind: 'ok',
        text:
          res.source === 'live'
            ? t('已提交云端解析并入待审队列。', 'Submitted to cloud parser and queued for review.')
            : t('网络不可达，已加入离线演示队列。刷新后将丢失。', 'Offline demo. This local draft will disappear on refresh.'),
      })
      setReplyText('')
    }
    setSubmitting(false)
  }

  const doReview = async (id: string, action: 'accept' | 'reject') => {
    if (!id.startsWith('local-')) {
      const result = await bridgeReview(id, action, tripId)
      if (!result.data) {
        setNotice({ kind: 'err', text: errorMessage(result) ?? t('网络不可达，云端审核未确认。请重试。', 'Offline. Cloud review unconfirmed. Please retry.') })
        return
      }
    }
    setPending((prev) => prev.filter((p) => p.id !== id))
    setNotice({
      kind: 'ok',
      text: action === 'accept' ? t('已采纳该待审项。', 'Item accepted.') : t('已驳回该待审项。', 'Item rejected.'),
    })
  }

  return (
    <section className="view">
      <header className="hero">
        <p className="kicker num">BRIDGE · copy-bridge</p>
        <h1>{t('CopyBridge 合规闭环', 'CopyBridge Compliance Loop')}</h1>
        <p className="lede">
          {t(
            '零模型费的外部 AI 桥接：一键生成脱敏行程上下文复制给 ChatGPT / Claude / 豆包等，把回复粘贴回来结构化入待审队列，逐条采纳或驳回。TripWright 自身不内嵌任何 AI 对话。',
            'Zero-model-fee external AI bridging: copy a sanitized trip context to ChatGPT / Claude / Doubao, paste the reply back for structured review. No AI chat is embedded here.',
          )}
        </p>
      </header>

      <div className="section-head">
        <h2>{t('第 1 步 · 生成脱敏上下文', 'Step 1 · Generate sanitized context')}</h2>
        {packBlocked ? (
          <span className="badge stale">{t('隐私安全闸拦截', 'Blocked by privacy gate')}</span>
        ) : packError ? (
          <span className="badge stale">{t('服务端错误', 'Server error')}</span>
        ) : packSource ? (
          <span className={packSource === 'live' ? 'badge verified' : 'badge assumption'}>
            {packSource === 'live' ? t('云端打包', 'Cloud pack') : t('本地打包（离线演示）', 'Local pack (offline demo)')}
          </span>
        ) : null}
      </div>
      <div className="bridge-box">
        <textarea
          rows={2}
          placeholder={t('（可选）这次想问外部 AI 的问题…', '(Optional) question for the external AI...')}
          value={question}
          onChange={(e) => setQuestion(e.target.value)}
        />
        <div className="bridge-actions">
          <button type="button" className="btn" disabled={packing} onClick={generatePack}>{t('生成行程脱敏上下文', 'Generate sanitized context')}</button>
        </div>
        {packError ? <div role="alert" className="note err">{packError}</div> : null}
        {promptText && !packBlocked ? (
          <>
            <pre className="prompt-preview">{promptText}</pre>
            <div className="bridge-actions">
              <button type="button" className="btn" onClick={doCopy}>
                {copied ? t('已复制到剪贴板 ✓', 'Copied to clipboard ✓') : t('一键复制给外部 AI', 'Copy for external AI')}
              </button>
              <span className="muted small">{t('共', 'Total')} {charCount} {t('字符（已做隐私扫描）', 'chars (privacy-scanned)')}</span>
            </div>
          </>
        ) : null}
      </div>

      <div className="section-head">
        <h2>{t('第 2 步 · 粘贴外部 AI 回复', 'Step 2 · Paste the external AI reply')}</h2>
        {ingestSource ? (
          <span className={ingestSource === 'live' ? 'badge verified' : 'badge assumption'}>
            {ingestSource === 'live' ? t('云端 ingest', 'Cloud ingest') : t('本地模拟 ingest（离线回退）', 'Local ingest (offline fallback)')}
          </span>
        ) : null}
      </div>
      <div className="bridge-box">
        <textarea
          rows={6}
          placeholder={t('把外部 AI 的回复原文（含 ---TRIPWRIGHT-REPLY-BEGIN--- / END--- 标记与 JSON）粘贴到这里…', 'Paste the raw external AI reply (with ---TRIPWRIGHT-REPLY-BEGIN--- / END--- markers and JSON) here...')}
          value={replyText}
          onChange={(e) => setReplyText(e.target.value)}
        />
        <div className="bridge-actions">
          <button type="button" className="btn" disabled={submitting} onClick={doIngest}>
            {submitting ? t('提交中…', 'Submitting...') : t('提交解析入待审队列', 'Submit for structured review')}
          </button>
        </div>
        {notice ? <div role={notice.kind === 'err' ? 'alert' : 'status'} className={notice.kind === 'ok' ? 'note positive' : notice.kind === 'warn' ? 'note warning' : 'note err'}>{notice.text}</div> : null}
      </div>

      <div className="section-head">
        <h2>{t('第 3 步 · 待审项（采纳 / 驳回）', 'Step 3 · Pending review (accept / reject)')}</h2>
      </div>
      {queueError && (
        <div role="alert" className="note err">
          {queueError}{' '}
          <button type="button" className="btn subtle" onClick={() => setReload(n => n + 1)}>
            {t('重试加载', 'Retry loading')}
          </button>
        </div>
      )}
      {pending.length === 0 ? (
        !queueError && <p className="muted">{t('暂无待审项。', 'No pending items yet.')}</p>
      ) : (
        <div className="pending-list">
          {pending.map((p) => (
            <article className={p.status === 'blocked_privacy' ? 'card blocked' : 'card'} key={p.id}>
              <div className="card-head">
                <div>
                  <strong>{p.summary}</strong>
                  <div className="muted small num">{p.id} · {p.createdAt}</div>
                </div>
                <span className={p.status === 'blocked_privacy' ? 'badge stale' : 'badge rec'}>
                  {p.id.startsWith('local-') ? t('离线演示', 'Offline demo') : t('待审', 'Pending')}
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
                    <span className="badge">{item.kind}</span>
                  </li>
                ))}
              </ul>
              <div className="bridge-actions">
                <button type="button" className="btn" onClick={() => doReview(p.id, 'accept')}>{t('采纳', 'Accept')}</button>
                <button type="button" className="btn subtle" onClick={() => doReview(p.id, 'reject')}>{t('驳回', 'Reject')}</button>
              </div>
            </article>
          ))}
        </div>
      )}
    </section>
  )
}
