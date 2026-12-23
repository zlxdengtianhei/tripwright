// Runs the built pages with a stand-in for WeChat, in Chinese and in English. Build with VITE_API_BASE=https://demo.example.invalid first.
import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
import { readFileSync } from 'node:fs'

const require = createRequire(import.meta.url)
const BASE = 'https://demo.example.invalid'
const settle = () => new Promise(done => setTimeout(done, 5))
let page, calls, logins, answer, title, clipboard, left

function wechat(language) {
  calls = []; logins = 0; left = 0
  for (const path of Object.keys(require.cache)) delete require.cache[path]
  globalThis.wx = {
    getAppBaseInfo: () => ({ language }),
    login: ({ success }) => { logins++; success({ code: 'code-' + logins }) },
    setNavigationBarTitle: options => { title = options.title },
    setClipboardData: async ({ data }) => { clipboard = data },
    navigateBack: () => { left++ },
    request: options => {
      assert(options.url.startsWith(BASE), options.url)
      const call = { path: options.url.slice(BASE.length), method: options.method, data: options.data, header: options.header }
      calls.push(call)
      const reply = answer(call)
      if (reply) options.success({ statusCode: 200, ...reply })
      else options.fail()
    },
  }
  globalThis.App = () => {}
  globalThis.Page = options => { page = { ...options, setData(update) { Object.assign(this.data, update) } } }
  require('../dist/app.js')
}

async function open(name, query = {}) {
  const path = '../dist/pages/' + name + '/index'
  delete require.cache[require.resolve(path + '.js')]
  require(path + '.js')
  const template = readFileSync(new URL(path + '.wxml', import.meta.url), 'utf8')
  for (const [, handler] of template.matchAll(/\bbind\w+="(\w+)"/g)) assert.equal(typeof page[handler], 'function', name + ': ' + handler)
  for (const [, word] of template.matchAll(/\bt\.(\w+)/g)) assert(page.data.t[word], name + ' has no words for ' + word)
  page.onLoad?.(query)
  page.onShow?.()
  await settle()
  return page
}
const typed = value => ({ detail: { value } })

const TRIP = {
  trip_id: 'lake', title: 'Lake weekend', version: 3, items: [{ text: 'Dinner needs vegetarian options' }],
  pending_checks: [{ question: 'Is the boat running?' }],
  plan: {
    places: [{ id: 'pier', name: 'Old Pier' }, { id: 'cafe', name: 'Reed Café' }],
    days: [
      { date: '2027-02-10', title: 'On the water', anchors: [{ id: 'a1', time: '18:00', text: 'Concert' }],
        plans: [{ tracks: [{ blocks: [{ id: 'b2', start: '11:00', place: 'pier', text: 'Row', note: 'bring gloves' }, { id: 'b1', start: '09:30', options: ['cafe'] }] }] },
          { tracks: [{ blocks: [{ id: 'x', start: '08:00', text: 'Not chosen' }] }] }] },
      { date: '2027-02-11', title: '2027-02-11', plans: [] },
    ],
  },
}
let token = 0
const site = ({ path, data, header }) => {
  if (path === '/api/v1/auth/wechat') return { data: { access_token: 'token-' + ++token } }
  if (header.Authorization !== 'Bearer token-' + token) return { statusCode: 401, data: { error: 'invalid_token' } }
  if (path === '/api/v1/trips') return { data: { trips: [{ trip_id: 'lake', title: 'Lake weekend', start: '2027-02-10', end: '2027-02-11' }] } }
  if (path === '/api/v1/trips/lake') return { data: TRIP }
  if (path === '/api/v1/trips/lake/ai-edit') return { data: { ...TRIP, version: 4 } }
  if (path === '/api/v1/auth/link-claim') return data.code === 'ABCD2345' ? { data: { account: 'Nora' } } : { statusCode: 404, data: { error: 'invalid_link_code' } }
  if (path === '/api/v1/copy-bridge/lake/export') return { data: { prompt_text: 'the main points in ' + data.lang } }
  if (path === '/api/v1/copy-bridge/lake/import') return data.raw_text.includes('4111') ? { statusCode: 422, data: { error: 'privacy_blocked' } } : { statusCode: 201, data: {} }
  return { statusCode: 404, data: { error: 'trip_not_found' } }
}

for (const [language, lang, when, words] of [
  ['zh_CN', 'zh', '2 月 10 日 周三', /我的行程/], ['en', 'en', 'Wed 10 Feb', /My trips/], ['sv', 'en', 'Wed 10 Feb', /My trips/],
]) {
  answer = site
  wechat(language)
  const list = await open('trips')
  assert.match(list.data.t.trips_title, words)
  assert.equal(list.data.state, 'ready')
  assert(list.data.trips[0].when.startsWith(when), list.data.trips[0].when)
  assert.deepEqual(calls.map(call => call.path), ['/api/v1/auth/wechat', '/api/v1/trips'])
  assert.deepEqual(calls[0].data, { code: 'code-1' })
  assert.equal(calls[1].header['Accept-Language'], lang)
  if (lang === 'en') assert.doesNotMatch(JSON.stringify([list.data, title]), /[\u3400-\u9fff]/)

  const trip = await open('trip', { id: 'lake' })
  assert.equal(title, 'Lake weekend')
  assert.deepEqual(trip.data.days[0].lines.map(line => [line.time, line.what, line.note]), [
    ['09:30', 'Reed Café', ''], ['11:00', 'Old Pier · Row', 'bring gloves'], ['18:00', 'Concert', '']])
  assert.deepEqual(trip.data.days.map(day => day.title), ['On the water', ''])
  assert.deepEqual([trip.data.wants, trip.data.checks], [['Dinner needs vegetarian options'], ['Is the boat running?']])
  assert.equal(logins, 1, 'pages share one sign-in')

  await trip.save()
  assert.equal(calls.at(-1).path, '/api/v1/trips/lake', 'nothing typed, nothing sent')
  trip.onDay(typed('1')); trip.onTime(typed('19:30')); trip.onText(typed('  Go to a concert '))
  await Promise.all([trip.save(), trip.save()])
  assert.deepEqual(calls.filter(call => call.path.endsWith('/ai-edit')).map(call => call.data),
    [{ add_block_text: 'Go to a concert', day_date: '2027-02-11', block_start: '19:30' }])
  assert.equal(trip.data.text, '')
  assert.match(trip.data.note, /4/)
  answer = call => call.path.endsWith('/ai-edit') ? { statusCode: 422, data: { error: 'time_taken', detail: 'Taken by “Row”. 15:30 would work.' } } : site(call)
  trip.onText(typed('Coffee')); await trip.save()
  assert.equal(trip.data.note, 'Taken by “Row”. 15:30 would work.', 'the site says why, and the page repeats it')
  assert.equal(trip.data.text, 'Coffee', 'what was typed stays')
  answer = site
  trip.choose({ currentTarget: { dataset: { kind: 'want' } } })
  trip.onText(typed('Never before 9:30'))
  await trip.save()
  assert.deepEqual(calls.at(-1).data, { add_requirement: 'Never before 9:30' })

  const link = await open('link')
  link.onCode(typed('wrong')); await link.look()
  assert.equal(link.data.step, 'enter')
  assert(link.data.message)
  link.onCode(typed(' ABCD2345 ')); await link.look()
  assert.deepEqual(calls.at(-1).data, { code: 'ABCD2345', agree: false }, 'looking must not claim')
  assert.equal(link.data.step, 'offer')
  assert.match(link.data.about, /Nora/)
  await link.agree()
  assert.deepEqual(calls.at(-1).data, { code: 'ABCD2345', agree: true })
  assert.equal(link.data.step, 'waiting')
  link.done()
  assert.equal(left, 1)

  const bridge = await open('bridge', { id: 'lake' })
  await bridge.copyTrip()
  assert.equal(clipboard, 'the main points in ' + lang)
  bridge.onReply(typed('card 4111')); await bridge.submit()
  assert(bridge.data.failed && bridge.data.reply === 'card 4111', 'a refused answer stays in the field')
  bridge.onReply(typed('Take the early boat')); await bridge.submit()
  assert.equal(bridge.data.reply, '')
  assert(!bridge.data.failed && bridge.data.message)
}

answer = call => call.path === '/api/v1/trips/lake' ? { data: { ...TRIP, plan: null } } : site(call)
const unplanned = await open('trip', { id: 'lake' })
unplanned.onText(typed('Somewhere by a lake'))
await unplanned.save()
assert.deepEqual(calls.at(-1).data, { add_requirement: 'Somewhere by a lake' }, 'without days there is nothing to add a plan to')
answer = site
console.log('List, trip, change, link and copy in Chinese, English and a third language OK')

// A token that ran out is replaced once; a site that keeps refusing is not asked forever.
const again = await open('trips')
token++
await again.load()
assert.equal(again.data.state, 'ready')
assert.equal(logins, 2)
const before = calls.length
answer = call => call.path === '/api/v1/auth/wechat' ? site(call) : { statusCode: 401, data: { error: 'invalid_token' } }
await again.load()
assert.equal(again.data.state, 'failed')
assert(calls.length - before <= 3)
for (const [reply, expected] of [[null, /server could not be reached/i], [{ statusCode: 502, data: { error: 'provider_unavailable' } }, /WeChat’s sign-in/],
  [{ statusCode: 500, data: '<html>' }, /did not work/i]]) {
  wechat('en')
  answer = () => reply
  assert.match((await open('trips')).data.message, expected)
}
console.log('Expired token, refused sign-in, offline and server errors OK')
