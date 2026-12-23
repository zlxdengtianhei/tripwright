import assert from 'node:assert/strict'
import { fileURLToPath } from 'node:url'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createServer } from 'vite'

const server = await createServer({
  root: fileURLToPath(new URL('../', import.meta.url)), esbuild: { jsx: 'automatic' },
  configFile: false, server: { middlewareMode: true, hmr: false, watch: null },
})
const LAUNCH = 'user=%7B%22id%22%3A7%7D&auth_date=1&hash=ab'
const at = (hash, search = '') => ({ hash, search })
globalThis.window = Object.assign(new EventTarget(), { location: at('') })
window.parent = window
try {
  const adapter = await server.ssrLoadModule('/src/hostAdapter.ts')
  const api = await server.ssrLoadModule('/src/api.ts')

  // Launch data counts only inside Telegram: in a browser it is a link that would sign the visitor in as someone else.
  const launched = '#tgWebAppData=' + encodeURIComponent(LAUNCH) + '&tgWebAppVersion=9.1'
  window.location = at(launched)
  assert.equal(adapter.telegramLaunch(), null)
  const posted = []
  window.TelegramWebviewProxy = { postEvent: name => posted.push(name) }
  assert.equal(adapter.telegramLaunch(), LAUNCH)
  window.location = at('#tgWebAppData=other&' + launched.slice(1))
  assert.equal(adapter.telegramLaunch(), null, 'two launches in one address cannot both be true')
  window.location = at('#budget')
  assert.equal(adapter.telegramLaunch(), null)
  window.location = at(launched, '?next=%2Fauth%2Flink')
  let sent
  globalThis.fetch = async (url, init) => {
    assert.equal(url, '/api/v1/auth/telegram')
    assert.equal(init.credentials, 'same-origin')
    sent = JSON.parse(init.body)
    return Response.json({ user: { user_id: 'demo-account' }, next: '/auth/link' })
  }
  assert.equal(await adapter.enterFromTelegram(LAUNCH), '/auth/link')
  assert.deepEqual(sent, { init_data: LAUNCH, next: '/auth/link', framed: false })
  assert.deepEqual(posted, ['web_app_ready', 'web_app_expand'])
  delete window.TelegramWebviewProxy
  window.parent = {}
  assert.equal(adapter.telegramLaunch(), LAUNCH, "Telegram's web client shows the page in a frame")
  await adapter.enterFromTelegram(LAUNCH)
  assert.equal(sent.framed, true)
  window.parent = window
  globalThis.fetch = async () => Response.json({ error: 'expired_init_data' }, { status: 401 })
  await assert.rejects(adapter.enterFromTelegram(LAUNCH), /expired_init_data/)
  console.log('Telegram launch: read only inside Telegram, one session request, frame and refusal OK')

  globalThis.fetch = async (url) => {
    const path = new URL(url, 'https://demo.example.invalid').pathname
    if (path === '/api/v1/auth/anonymous') return Response.json({ access_token: 'demo-session', user: { user_id: 'demo-account' } })
    if (path.endsWith('/canvases')) return Response.json({ canvases: [{ slug: 'vienna-alps-demo' }] })
    if (path === '/api/v1/copy-bridge/vienna-alps-demo/pending') {
      return Response.json({
        trip_id: 'vienna-alps-demo',
        pending: [{ import_id: 'preview-1', created_at: '2027-02-08T09:00:00Z', parsed: { status: 'pending_review', summary: 'demo', items: [], warnings: [] } }],
      })
    }
    return new Response(null, { status: 503 })
  }
  assert.equal((await api.loadCanvases()).source, 'live')
  assert.equal((await api.bridgePending()).data[0].id, 'preview-1')
  const failedReview = await api.bridgeReview('preview-1', 'accept')
  assert.equal(failedReview.source, 'live')
  assert.equal(failedReview.status, 503)
  assert.equal(failedReview.errorKind, 'server')
  assert.equal(failedReview.data, null)
  assert.equal((await api.loadCanvas('vienna-alps-demo')).source, 'demo')
  console.log('Canvas fallback, pending list and HTTP 503 review failure OK')

  const meta = { trip_id: 'sample-journey', title: { zh: '云朵岛', en: 'Cloud Isle' }, dates: '2031' }
  globalThis.fetch = async (url, init) => {
    assert.equal(init.credentials, 'same-origin')
    if (url.endsWith('/canvases')) return Response.json({ canvases: [{ slug: 'journey' }], trip_meta: meta })
    assert(url.startsWith('/api/v1/copy-bridge/sample-journey/'))
    return Response.json({ prompt_text: 'sample', pending: [], import_id: 'draft', summary: 'test' })
  }
  const catalog = await api.loadCanvases()
  const askedFor = []
  const answer = globalThis.fetch
  globalThis.fetch = async (url, init) => { askedFor.push(url); return answer(url.split('?')[0], init) }
  window.location.search = '?trip=sample-journey'
  await api.loadCanvases()
  assert.equal(askedFor[0], '/api/v1/canvases?trip=sample-journey', 'a page must name the trip in its address')
  window.location.search = ''
  globalThis.fetch = answer
  assert.deepEqual(catalog.tripMeta, meta)
  assert.equal((await api.bridgePack('test', meta.trip_id)).data.promptText, 'sample')
  assert.equal((await api.bridgeIngest('test', meta.trip_id)).data.id, 'draft')
  assert.deepEqual((await api.bridgePending(meta.trip_id)).data, [])
  assert.equal((await api.bridgeReview('draft', 'accept', meta.trip_id)).data.reviewed, 'draft')
  console.log('Live metadata, same-origin cookies and all four dynamic bridge paths OK')

  api.resetSessionForTest()
  globalThis.fetch = async (url, init) => {
    assert(!url.includes('/auth/'), 'a signed-in page must not open a guest account')
    if (url.endsWith('/canvases')) return Response.json({ canvases: [], signed_in: true })
    assert.equal(init.headers.get('Authorization'), null)
    return Response.json({ prompt_text: JSON.parse(init.body).lang })
  }
  assert.equal((await api.loadCanvases()).noTrips, true)
  assert.equal((await api.bridgePack('test', 'mine', 'en')).data.promptText, 'en')
  globalThis.fetch = async () => Response.json({ canvases: [], signed_in: true, trip_meta: { trip_id: 'mine', title: 'Mine', dates: '' } })
  const empty = await api.loadCanvases()
  assert.deepEqual([empty.noTrips, empty.unplanned, empty.tripMeta.trip_id], [false, true, 'mine'])
  for (const answer of [() => Response.json({ error: 'trip_not_found' }, { status: 404 }), () => new Response('Internal Server Error', { status: 500 })]) {
    globalThis.fetch = async () => answer()
    assert.equal((await api.loadCanvases()).failed, true, 'the example must not stand in for a trip that cannot be read')
  }
  globalThis.fetch = async () => new Response('<h1>Not found</h1>', { status: 404 })
  assert.equal((await api.loadCanvases()).failed, false, 'a static copy of the page still shows the example')
  globalThis.fetch = async () => Response.json({ error: 'login_required' }, { status: 401 })
  assert.deepEqual([(await api.loadCanvases()).status, (await api.loadCanvases()).locked], [401, false])
  globalThis.fetch = async () => Response.json({ error: 'site_passcode_required' }, { status: 401 })
  assert.equal((await api.loadCanvases()).locked, true)
  console.log('Cookie sign-in, empty account, sign-in door and passcode door OK')

  const i18n = await server.ssrLoadModule('/src/i18n.ts')
  for (const [search, cookie, languages, expected] of [
    ['', '', ['zh-CN', 'en'], 'zh'], ['', '', ['sv-SE'], 'en'], ['', '', ['sv-SE', 'zh-TW'], 'zh'],
    ['', 'x=1; tw_lang=en', ['zh-CN'], 'en'], ['?lang=zh', 'tw_lang=en', ['en-US'], 'zh'], ['?lang=xx', '', ['en-US'], 'en'],
  ]) {
    globalThis.document = { cookie }
    window.location = { search }
    Object.defineProperty(globalThis, 'navigator', { value: { languages }, configurable: true })
    assert.equal(i18n.detectLang(), expected)
  }
  console.log('Language order: address, saved choice, browser, English OK')

  const { CanvasView } = await server.ssrLoadModule('/src/App.tsx')
  const both = (zh, en) => ({ zh, en })
  const page = (...blocks) => renderToStaticMarkup(createElement(i18n.LangContext.Provider,
    { value: { lang: 'en', setLang() {}, t: (_zh, en) => en } },
    createElement(CanvasView, { tripId: 'sample', ir: {
      title: both('标题', 'Page title'), root: 'root',
      elements: { root: { type: 'PageShell', props: {}, children: blocks.map((_, i) => 'b' + i) },
        ...Object.fromEntries(blocks.map((block, i) => ['b' + i, block])) },
    } })))
  const note = { type: 'MarkdownNote', props: { title: null, body: both('先带水', 'Bring water') } }
  const matrix = page({ type: 'DecisionMatrix', props: {
    title: both('选馆', 'Pick a gym'), criteria: [{ key: 'near', label: both('近', 'Near'), weight: 2 }],
    options: [{ id: 'o1', label: both('岩壁甲', 'Gym A'), scores: { near: 4 }, weightedScore: 8, summary: both('离家近', 'Close by') }],
  } })
  for (const text of ['Page title', 'Pick a gym', 'Near', 'Gym A', '>4<', '>8<', 'Close by']) assert(matrix.includes(text), text)
  const future = page(note, { type: 'NotInventedYet', props: { id: 'secret-id', rows: [{ label: both('缆车', 'Cable car') }] } })
  assert(future.includes('Bring water') && future.includes('Cable car') && !future.includes('secret-id'))
  const cards = page({ type: 'SpotCardGrid', props: { cards: [] } }, note)
  assert(cards.includes('Bring water') && cards.split('<h1').length === 2)
  console.log('Decision tables, unknown blocks and notes beside a main view are all shown OK')

  const tab = new Map()
  window.sessionStorage = {
    getItem: key => tab.get(key) ?? null,
    setItem: (key, value) => tab.set(key, value),
    removeItem: key => tab.delete(key),
  }
  api.resetSessionForTest()
  globalThis.fetch = async () => { throw new TypeError('offline') }
  for (const [sample, label] of [
    ['guest@example.invalid', '邮箱'], ['13800138000', '电话'], ['4111111111111111', '银行卡'],
    ['订单号 ZX78AB', '订单'], ['sk-fictional123', '密钥'], ['11010120000101001X', '身份证'], ['FX20300714A', '票据'],
  ]) {
    const { sanitized, findings } = api.localPrivacyScan(sample)
    assert(findings.some(s => s.includes(label)))
    assert(sanitized.includes('●') && !sanitized.includes(sample))
    const blocked = await api.bridgePack(sample)
    assert.equal(blocked.data.blocked, true)
    assert.equal(blocked.data.promptText, '')
    assert.equal(blocked.errorKind, 'network')
    const draft = await api.bridgeIngest(sample)
    assert.equal(draft.data.status, 'blocked_privacy')
    assert.deepEqual(draft.data.items, [])
  }
  console.log('Offline privacy masking and blocking for all seven categories OK')

  api.resetSessionForTest()
  assert.equal((await api.bridgePack('train', meta.trip_id)).data.promptText, '')
  assert.equal((await api.bridgeIngest('train', meta.trip_id)).data, null)
  const offline = await api.bridgePack('train')
  assert.equal(offline.source, 'demo')
  assert.equal(offline.errorKind, 'network')
  assert.equal(offline.status, null)
  assert(offline.data.promptText)
  assert((await api.bridgeIngest('train')).data.id.startsWith('local-'))
  let logins = 0
  let loginStatus = 200
  let businessStatus = 200
  const headers = []
  globalThis.fetch = async (url, init) => {
    if (url.endsWith('/auth/anonymous')) {
      logins++
      return loginStatus === 200
        ? Response.json({ access_token: 'guest-' + logins, user: { user_id: 'guest' } })
        : Response.json({ message: 'login failed' }, { status: loginStatus })
    }
    headers.push(init.headers.get('Authorization'))
    if (businessStatus !== 200) return Response.json({ error: businessStatus === 422 ? 'privacy_blocked' : 'request failed' }, { status: businessStatus })
    if (url.endsWith('/pending')) return Response.json({ pending: [{ import_id: 'server-item' }] })
    return Response.json({ prompt_text: 'live prompt' })
  }
  const [pack, queue] = await Promise.all([api.bridgePack('train'), api.bridgePending()])
  assert.equal(pack.source, 'live')
  assert.equal(pack.data.promptText, 'live prompt')
  assert.equal(queue.data[0].id, 'server-item')
  assert.equal(logins, 1)
  assert.deepEqual(headers, ['Bearer guest-1', 'Bearer guest-1'])
  const refreshed = await server.ssrLoadModule('/src/api.ts?refreshed')
  assert.equal((await refreshed.bridgePending()).data[0].id, 'server-item')
  assert.equal(logins, 1)
  assert.equal(headers.at(-1), 'Bearer guest-1')
  console.log('Reconnect after first network failure, shared login and tab restoration OK')

  for (businessStatus of [404, 500, 403, 502, 503, 401]) {
    const [exported, imported, pending, reviewed] = await Promise.all([
      api.bridgePack('train'), api.bridgeIngest('train'), api.bridgePending(), api.bridgeReview('server-item', 'reject'),
    ])
    for (const result of [exported, imported, pending, reviewed]) {
      assert.equal(result.source, 'live')
      assert.equal(result.errorKind, 'server')
      assert.equal(result.status, businessStatus)
      assert(result.error.includes(String(businessStatus)) && result.error.includes('request failed'))
    }
    assert.equal(exported.data.promptText, '')
    assert.equal(exported.data.blocked, false)
    assert.equal(imported.data, null)
    assert.equal(reviewed.data, null)
  }
  assert.equal(tab.size, 0)
  loginStatus = 503
  const denied = await api.bridgePending()
  assert.equal(denied.source, 'live')
  assert.equal(denied.status, 503)
  assert(denied.error.includes('login failed'))
  loginStatus = 200
  businessStatus = 422
  const privacy = await api.bridgePack('train')
  assert.equal(privacy.errorKind, 'privacy')
  assert.equal(privacy.data.promptText, '')
  assert.equal(privacy.data.blocked, true)
  assert.equal((await api.bridgeIngest('train')).data.status, 'blocked_privacy')
  assert.equal(logins, 3)
  globalThis.fetch = async () => new Response('bad gateway', { status: 502 })
  assert.equal((await api.bridgePack('train')).status, 502)
  console.log('Live 4xx/5xx, invalid JSON, expired session, login retry and privacy block OK')

  const { EvidenceGraphView } = await server.ssrLoadModule('/src/views/EvidenceGraphView.tsx')
  for (const summary of [null, undefined, { verified_ratio: NaN }]) {
    const graph = { summary, edges: [], nodes: [
      { id: 'r', kind: 'requirement', status: 'satisfied', label: 'Train' },
      { id: 'e', kind: 'evidence', verified: true, label: 'Schedule' },
      { id: 'g', kind: 'pending', label: 'Gap' },
    ] }
    const html = renderToStaticMarkup(createElement(EvidenceGraphView, { graph }))
    assert(html.includes('50%') && html.includes('1/1') && !html.includes('NaN'))
  }
  console.log('Graph render with null, missing and non-finite summary OK')
} finally {
  await server.close()
}
