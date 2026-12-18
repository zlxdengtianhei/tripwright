import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
import { readFileSync } from 'node:fs'

const require = createRequire(import.meta.url)
let app, page, clipboard
const calls = []
globalThis.App = options => { app = options }
globalThis.getApp = () => app
globalThis.Page = options => {
  page = { ...options, setData(update) { Object.assign(this.data, update) } }
}
globalThis.wx = {
  request(options) { calls.push(options) },
  setClipboardData(options) { clipboard = options.data; options.success() },
}
require('../dist/app.js')
function load(name) {
  const path = '../dist/pages/' + name + '/index'
  delete require.cache[require.resolve(path + '.js')]
  require(path + '.js')
  const template = readFileSync(new URL(path + '.wxml', import.meta.url), 'utf8')
  for (const [, fn] of template.matchAll(/bind\w+="(\w+)"/g)) {
    assert.equal(typeof page[fn], 'function', name + ': ' + fn)
  }
  return page
}

const change = (key, value) => ({ currentTarget: { dataset: { key } }, detail: { value } })
const budget = load('budget')
const initial = structuredClone(budget.data)
assert.equal(initial.total, '€905.00')
assert.equal(initial.combo, '€948.00')
budget.changeDay(change('day4_resort', '1'))
assert.deepEqual(budget.data.days.map(d => d.changed), [false, false, true])
assert.equal(budget.data.total, '€962.00')
budget.changeSlider(change('rental_days', 3))
assert.equal(budget.data.total, '€1,020.00')
assert.equal(budget.data.combo, '€1,006.00')
budget.changeSlider(change('people', 99))
assert.equal(budget.data.total, '€1,020.00')
const { gyms, outline } = load('topics').data
assert.deepEqual(gyms.map(g => g.price), ['€16.50', '€15.00', '€18.00'])
assert.equal(outline.length, 3)
assert(outline.every(row => gyms.some(g => [g.evidence, g.hoursEvidence].includes(row.ref))))
console.log('Budget and three gyms OK')

const reply = { detail: { value: '  核对换乘时间  ' } }
app.globalData.apiBase = ''
const offline = load('bridge')
offline.onReply(reply)
offline.submit()
assert.equal(calls.length, 0)
assert.equal(offline.data.reply, reply.detail.value)
app.globalData.apiBase = 'https://demo.example.invalid'
app.globalData.authToken = ''
const bridge = load('bridge')
bridge.copyTrip()
assert.doesNotMatch(clipboard, /Lina|Jonas/)
assert(clipboard.includes('---TRIPWRIGHT-REPLY-BEGIN---'))
assert(clipboard.includes('---TRIPWRIGHT-REPLY-END---'))
const copied = JSON.parse(clipboard.split('\n')[1])
assert.equal(copied.trip_id, 'vienna-alps-demo')
assert.equal(copied.estimated_total, budget.data.total)
assert.match(copied.days[3], /Semmering/)
budget.reset()
assert.deepEqual(budget.data, initial)
bridge.submit()
assert.equal(calls.length, 0)
bridge.onReply(reply)
// First submit bootstraps anonymous guest session before posting import
bridge.submit()
assert.equal(calls.length, 1)
const authReq = calls.pop()
assert.equal(authReq.url, 'https://demo.example.invalid/api/v1/auth/anonymous')
authReq.success({ statusCode: 200, data: { access_token: 'guest-tok' } })
assert.equal(calls.length, 1)
const firstImport = calls.pop()
firstImport.fail()
firstImport.complete()
assert.equal(bridge.data.reply, reply.detail.value)
for (const response of [{ statusCode: 403 }, { statusCode: 422, data: { error: 'privacy_blocked', status: 'blocked_privacy' } }]) {
  bridge.submit()
  bridge.submit()
  assert.equal(calls.length, 1)
  const req = calls.pop()
  req.success(response)
  req.complete()
  assert.equal(bridge.data.reply, reply.detail.value)
  assert(bridge.data.message)
}
bridge.submit()
const request = calls.pop()
assert.equal(request.url, 'https://demo.example.invalid/api/v1/copy-bridge/vienna-alps-demo/import')
assert.equal(request.method, 'POST')
assert.equal(request.header.Authorization, 'Bearer guest-tok')
assert.deepEqual(request.data, { raw_text: '核对换乘时间' })
request.success({ statusCode: 201, data: { import_id: 'imp_1', status: 'pending_review' } })
request.complete()
assert.match(bridge.data.message, /已进入待审/)
assert.equal(bridge.data.reply, '')
console.log('Reset, clipboard, offline, duplicate, network, HTTP, privacy and pending receipt OK (mock wx)')
