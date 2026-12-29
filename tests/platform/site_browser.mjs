// Drives a real Chrome over its debugging port through the hosted site; run by test_site_browser.py.
// Usage: node site_browser.mjs <origin> [folder for screenshots]. Needs Node 22 (built-in WebSocket) and Chrome.
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

const EXTERNAL_TILE = /^https:\/\/tile\.openstreetmap\.de\/\d+\/\d+\/\d+\.png$/
const [origin, shots] = process.argv.slice(2)
if (shots) mkdirSync(shots, { recursive: true })
const sleep = ms => new Promise(done => setTimeout(done, ms))
const profile = mkdtempSync(join(tmpdir(), 'tw-'))
const chrome = spawn(process.env.CHROME || 'google-chrome', ['--headless=new', '--no-sandbox', '--hide-scrollbars',
  '--remote-debugging-port=0', '--user-data-dir=' + profile, 'about:blank'], { stdio: 'ignore' })

async function connect() {
  const file = join(profile, 'DevToolsActivePort')
  for (let i = 0; i < 300 && !existsSync(file); i++) await sleep(100)
  const port = readFileSync(file, 'utf8').split('\n')[0]
  const targets = await (await fetch(`http://127.0.0.1:${port}/json`)).json()
  const socket = new WebSocket(targets.find(target => target.type === 'page').webSocketDebuggerUrl)
  await new Promise((done, failed) => { socket.onopen = done; socket.onerror = failed })
  const waiting = new Map()
  const problems = []
  let onVisit = () => {}
  let id = 0
  socket.onmessage = event => {
    const message = JSON.parse(event.data)
    if (message.id) { waiting.get(message.id)?.(message); waiting.delete(message.id) }
    if (message.method === 'Page.frameNavigated' && !message.params.frame.parentId) onVisit(message.params.frame.url)
    if (message.method === 'Runtime.exceptionThrown') problems.push(message.params.exceptionDetails.exception?.description)
    if (message.method === 'Log.entryAdded' && message.params.entry.source === 'security') problems.push(message.params.entry.text)
    if (message.method === 'Network.requestWillBeSent') {
      const url = message.params.request.url
      if (url.startsWith('http') && !url.startsWith(origin) && !EXTERNAL_TILE.test(url)) problems.push('request to another host: ' + url)
    }
  }
  const send = (method, params = {}) => new Promise((done, failed) => {
    waiting.set(++id, reply => reply.error ? failed(new Error(method + ': ' + reply.error.message)) : done(reply.result))
    socket.send(JSON.stringify({ id, method, params }))
  })
  for (const domain of ['Page', 'Runtime', 'Log', 'Network']) await send(domain + '.enable')
  return { send, problems, visited: listen => { onVisit = listen } }
}

const page = await connect()
const read = async expression => (await page.send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true })).result.value

async function settle(expected) {
  for (let i = 0; i < 200; i++) {
    try {
      const ready = await read(`document.readyState === 'complete' && !document.documentElement.dataset.left`)
      if (ready && (!expected || await read(`Boolean(${expected})`))) return
    } catch { /* The old document is going away. */ }
    await sleep(50)
  }
  throw new Error(`Page did not settle: ${await read('location.href')} waiting for ${expected}\n${await read('document.body.innerText.slice(0, 600)')}`)
}
async function leave(action, expected) {
  await read(`document.documentElement.dataset.left = '1'`)
  await action()
  await settle(expected)
}
const open = (path, expected) => leave(() => page.send('Page.navigate', { url: origin + path }), expected)
const click = selector => read(`document.querySelector(${JSON.stringify(selector)}).click()`)
const browserLanguage = tag => page.send('Network.setUserAgentOverride', { userAgent: 'Mozilla/5.0 Chrome', acceptLanguage: tag })
const width = (w, h = 900) => page.send('Emulation.setDeviceMetricsOverride', { width: w, height: h, deviceScaleFactor: 1, mobile: false })

const KEYS = { Tab: 9, Enter: 13, ' ': 32 }
async function press(key) {
  const text = key === 'Enter' ? '\r' : key.length === 1 ? key : undefined
  const code = KEYS[key] ?? key.toUpperCase().charCodeAt(0)
  await page.send('Input.dispatchKeyEvent', { type: 'keyDown', key, text, windowsVirtualKeyCode: code })
  await page.send('Input.dispatchKeyEvent', { type: 'keyUp', key, windowsVirtualKeyCode: code })
}
async function tabTo(selector) {
  for (let i = 0; i < 60; i++) {
    if (await read(`document.activeElement?.matches(${JSON.stringify(selector)})`)) {
      assert.notEqual(await read(`getComputedStyle(document.activeElement).outlineStyle`), 'none', 'focus is invisible on ' + selector)
      return
    }
    await press('Tab')
  }
  throw new Error('The keyboard cannot reach ' + selector)
}
const type = text => page.send('Input.insertText', { text })
const typeDate = async digits => { for (const digit of digits) await press(digit) }

async function speaks(lang, where) {
  assert.equal(await read('document.documentElement.lang'), lang === 'zh' ? 'zh-CN' : 'en', where)
  const visible = await read('document.querySelector("main").innerText')
  // An English page may hold Chinese only in the traveler's own words, and these tests write none.
  assert.equal(/[\u3400-\u9fff]/.test(visible), lang === 'zh', `${where}: ${visible.slice(0, 400)}`)
  assert.equal(/[\u3400-\u9fff]/.test(await read('document.title')), lang === 'zh', where + ' title')
}
const ESCAPED = `[...document.querySelectorAll('main form')].flatMap(form => {
  const box = form.getBoundingClientRect()
  const fields = [...form.querySelectorAll('input:not([type=hidden]),select,textarea,button')].map(field => [field, field.getBoundingClientRect()])
    .filter(([, area]) => area.width)
  return fields.filter(([field, area]) => area.right > box.right + 1 || fields.some(([other, next]) => other !== field
    && area.left < next.left && area.right > next.left + 1 && area.top < next.bottom - 1 && next.top < area.bottom - 1)).map(([field]) => field.name)
})`
async function look(name) {
  for (const w of [1920, 1440, 390]) {
    await width(w)
    await sleep(80)
    const size = await read('({ content: document.documentElement.scrollWidth, height: document.documentElement.scrollHeight })')
    assert(size.content <= w, `${name} is ${size.content}px wide in a ${w}px window`)
    assert.deepEqual(await read(ESCAPED), [], `${name} at ${w}px: a field leaves its form or covers its neighbor`)
    if (!shots) continue
    await width(w, size.height)
    const { data } = await page.send('Page.captureScreenshot', { format: 'png' })
    writeFileSync(join(shots, `${name}-${w}.png`), Buffer.from(data, 'base64'))
  }
  await width(1440)
}

try {
  await width(1440)
  for (const [tag, lang] of [['zh-CN,zh;q=0.9,en;q=0.8', 'zh'], ['en-US,en;q=0.9', 'en'], ['sv-SE,sv;q=0.9', 'en']]) {
    await browserLanguage(tag)
    for (const [path, name] of [['/', 'home'], ['/example', 'example'], ['/connect', 'connect'], ['/privacy', 'privacy'], ['/auth/login', 'login'], ['/no-such-page', 'missing']]) {
      await open(path)
      await speaks(lang, `${tag} ${path}`)
      if (!tag.startsWith('sv')) await look(`${name}-${lang}`)
    }
  }

  // An English visitor signs in, creates a trip and adds to it with the keyboard alone.
  await browserLanguage('en-US,en;q=0.9')
  await open('/')
  await tabTo('.hero a[href="/auth/login"]')
  await leave(() => press('Enter'))
  await tabTo('[data-test-login=alice]')
  await leave(() => press('Enter'), 'document.querySelector("[data-create-trip-form]")')
  await look('trips-empty-en')
  await tabTo('[name=title]')
  await type('Three days in Vienna')
  await tabTo('[name=start]')
  await typeDate('02102027')
  await tabTo('[name=end]')
  await typeDate('02122027')
  await tabTo('[name=areas]')
  await type('Vienna, Wachau')
  await tabTo('[name=requirements]')
  await type('Never leave before 9:30\nDinner needs vegetarian options')
  await tabTo('[data-create-trip-form] button')
  await leave(() => press('Enter'), 'location.pathname.startsWith("/trips/three-days")')
  await speaks('en', 'new trip')
  assert.equal(await read('document.querySelectorAll(".aside .wants li").length'), 2)
  await tabTo('.aside details:nth-of-type(1) summary')
  await press('Enter')
  await tabTo('[name=add_block_text]')
  await type('Go to a concert')
  await read(`document.querySelector('[name=block_start]').value = '19:30'`)
  await tabTo('[data-ai-edit-form] button')
  await leave(() => press('Enter'), 'document.querySelector(".stops")')
  assert.match(await read('document.querySelector(".stops").innerText'), /19:30\s+Go to a concert/)
  const trip = await read('location.pathname')
  const views = await read('[...document.querySelectorAll(".views a")].map(a => a.getAttribute("href"))')
  await read(`document.querySelectorAll('.aside details').forEach(part => { part.open = true })`)
  await look('trip-open-en')
  await read(`document.querySelectorAll('.aside details').forEach(part => { part.open = false })`)
  await look('trip-en')

  // One sentence: shown first, dropped without a trace, then accepted, then taken back.
  const plan = () => read('document.querySelector(".stops").innerText')
  const version = () => read('document.querySelector("[data-trip-version]").dataset.tripVersion')
  const [planBefore, versionBefore] = [await plan(), await version()]
  const ask = async () => {
    await tabTo('[name=sentence]')
    await type('The concert should start later')
    await tabTo('[data-wait] button')
    // Chrome answers the key press only when the next page is there, so the page itself notes what it showed meanwhile.
    await read(`document.addEventListener('submit', event => {
      sessionStorage.meanwhile = event.target.innerText + event.target.querySelector('button').disabled })`)
    await leave(() => press('Enter'), 'document.querySelector(".answer")')
    assert.match(await read('sessionStorage.meanwhile'), /Reading the trip[^]*true$/)
  }
  await ask()
  assert.match(await read('document.querySelector(".answer del").innerText'), /^19:30/)
  assert.match(await read('document.querySelector(".answer ins").innerText'), /^20:15–22:00 Go to a concert/)
  assert.deepEqual([await plan(), await version()], [planBefore, versionBefore], 'a draft changed the trip')
  await speaks('en', 'draft')
  await look('trip-draft-en')
  await tabTo('[value=discard]')
  await leave(() => press('Enter'), '!document.querySelector(".answer")')
  assert.deepEqual([await plan(), await version()], [planBefore, versionBefore], 'a dropped draft changed the trip')
  await ask()
  await leave(() => click('.lang a[hreflang=zh-CN]'))
  await look('trip-draft-zh')
  await leave(() => click('.lang a[hreflang=en]'))
  await tabTo('[value=adopt]')
  await leave(() => press('Enter'), 'document.querySelector(".saved")')
  assert.match(await plan(), /20:15/)
  assert.notEqual(await version(), versionBefore)
  await look('trip-saved-en')
  await tabTo('[value=undo]')
  await leave(() => press('Enter'), '!document.querySelector(".saved")')
  assert.equal(await plan(), planBefore)

  // One switch holds on every page, after a reload, and in the web app; a switch in the app holds on the site.
  await leave(() => click('.lang a[hreflang=zh-CN]'))
  const isChinese = where => read('document.documentElement.lang').then(lang => assert.equal(lang, 'zh-CN', where))
  await isChinese('after the switch')
  await leave(() => page.send('Page.reload'))
  await isChinese('after a reload')
  await look('trip-zh')
  for (const path of ['/', '/connect', '/example', ...views.filter(path => path.startsWith('/t/'))]) {
    await open(path)
    await isChinese(path)
  }
  await open('/')
  await look('trips-zh')
  const app = views.find(path => path.startsWith('/app/'))
  await open(app, 'document.querySelector(".tabs")')
  await settle('!document.querySelector("main").innerText.includes("正在打开")')
  await isChinese(app)
  assert.match(await read('document.querySelector(".tabs").innerText'), /每日行程/)
  await look('app-zh')
  await read(`[...document.querySelectorAll('.lang button')].find(button => button.textContent === 'EN').click()`)
  await settle('document.documentElement.lang === "en" && document.querySelector(".tabs").innerText.includes("Day by day")')
  await look('app-en')
  await read(`[...document.querySelectorAll('.tab')].at(-1).click()`)
  await settle('document.querySelector("textarea")')
  await look('app-ask-en')
  await read(`document.querySelector('.bridge-box button').click()`)
  await settle('document.querySelector(".prompt-preview")')
  assert.match(await read('document.querySelector(".prompt-preview").innerText'), /Never leave before 9:30/)
  await read(`{
    const box = document.querySelectorAll('textarea')[1]
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set.call(box, '---TRIPWRIGHT-REPLY-BEGIN---' + JSON.stringify({
      summary: 'Two ideas', requirements: ['Bring warm shoes'], schedule_suggestions: [{ day: '2027-02-11', change: 'Move the walk to the morning' }],
    }) + '---TRIPWRIGHT-REPLY-END---')
    box.dispatchEvent(new Event('input', { bubbles: true }))
  }`)
  await read(`document.querySelectorAll('.bridge-box')[1].querySelector('button').click()`)
  await settle('document.querySelector(".pending-list .btn")')
  await click('.pending-list .btn')
  await settle('document.querySelector(".note.positive")?.innerText.includes("Saved to the trip")')
  assert.match(await read('document.querySelector(".note.positive").innerText'), /1 of them would change the schedule/)
  await look('app-adopted-en')
  await open(trip)
  await speaks('en', 'back on the trip page')
  assert.match(await read('document.querySelector(".aside .wants").innerText'), /Bring warm shoes/)
  const canvas = views.find(path => path.startsWith('/t/'))
  await open(canvas)
  await speaks('en', canvas)
  await look('view-en')
  await click('[data-lang-button=zh]')
  await open('/')
  await isChinese('after a switch on a trip view')

  // A second trip asks whether what was said for good on the first one still holds.
  await read(`document.querySelector('[name=title]').value = '海边两天'; document.querySelector('[name=start]').value = '2027-05-01'
    document.querySelector('[name=end]').value = '2027-05-02'`)
  await leave(() => click('[data-create-trip-form] button'), 'document.querySelector(".ask")')
  await look('trip-carried-zh')
  const asked = await read('document.querySelectorAll(".ask").length')
  await leave(() => click('.ask [value=no]'), 'document.querySelector(".wants")')
  assert.equal(await read('document.querySelectorAll(".ask").length'), asked - 1)
  await open('/')

  // Signing out ends at a page in the same language; the app then asks to sign in and comes back.
  await leave(() => click('a.account'))
  await look('account-zh')
  await leave(() => click('form[action="/auth/logout"] button'))
  await isChinese('signed out')
  await open('/app/', 'location.pathname !== "/app/"')
  assert.equal(await read('location.pathname + location.search'), '/auth/login?next=%2Fapp%2F')

  // Telegram adds the launch data after the #. In a plain browser it is only a link, and must not sign anyone in.
  const launch = '/app/#tgWebAppData=' + encodeURIComponent(process.env.TELEGRAM_LAUNCH) + '&tgWebAppVersion=9.1&tgWebAppPlatform=ios'
  await open('/connect')
  await open(launch, 'location.pathname !== "/app/"')
  assert.equal(await read('location.pathname'), '/auth/login')
  await page.send('Page.addScriptToEvaluateOnNewDocument', { source: 'window.TelegramWebviewProxy = { postEvent() {} }' })
  const seen = []
  page.visited(url => seen.push(new URL(url).pathname))
  await open(launch, 'document.querySelector("[data-create-trip-form]")')
  assert.deepEqual(seen, ['/app/', '/'], 'no sign-in page on the way')
  await isChinese('opened from Telegram')
  await look('telegram-first-zh')
  for (const [name, value] of [['title', '湖边周末'], ['start', '2027-02-10'], ['end', '2027-02-11']]) {
    await read(`document.querySelector('[name=${name}]').value = '${value}'`)
  }
  await leave(() => click('[data-create-trip-form] button'), 'location.pathname.startsWith("/trips/")')
  await open('/connect')
  await open(launch, 'document.querySelector(".triplist")')
  assert.match(await read('document.querySelector(".triplist").innerText'), /湖边周末/)
  await look('telegram-trips-zh')
  await open('/auth/link')
  await look('telegram-link-zh')
  assert.deepEqual(page.problems, [])
  console.log('site browser checks passed')
} finally {
  const gone = new Promise(done => chrome.once('exit', done))
  await page.send('Browser.close')
  await gone
  rmSync(profile, { recursive: true, force: true, maxRetries: 20, retryDelay: 100 })
}
