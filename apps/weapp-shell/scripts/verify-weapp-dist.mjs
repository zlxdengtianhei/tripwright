import assert from 'node:assert/strict'
import { readdirSync, readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { join, relative, sep } from 'node:path'

const root = fileURLToPath(new URL('../dist/', import.meta.url))
const pages = ['budget', 'topics', 'bridge'].map(name => 'pages/' + name + '/index')
const files = new Map()
let bytes = 0
for (const entry of readdirSync(root, { recursive: true, withFileTypes: true })) {
  if (entry.isDirectory()) continue
  assert(entry.isFile(), 'Unexpected non-file: ' + entry.name)
  const path = join(entry.parentPath, entry.name)
  const buffer = readFileSync(path)
  bytes += buffer.length
  files.set(relative(root, path).split(sep).join('/'), buffer.toString('utf8'))
}
console.log(files.size + ' files, ' + bytes + ' bytes / 2097152 (target < 200000)')
assert(bytes < 2097152, 'Main package too large')

const required = ['app.js', 'app.json', 'app.wxss', 'project.config.json',
  ...pages.flatMap(page => ['wxml', 'wxss', 'js', 'json'].map(ext => page + '.' + ext))]
for (const name of required) {
  assert(files.get(name)?.trim(), 'Missing or empty: ' + name)
  if (name.endsWith('.json')) JSON.parse(files.get(name))
}
const app = JSON.parse(files.get('app.json'))
assert.deepEqual(app.pages, pages)
assert.deepEqual(app.tabBar.list.map(tab => tab.pagePath), pages)
assert.equal(JSON.parse(files.get('project.config.json')).miniprogramRoot, './')
console.log(required.length + ' required files and all 3 tabs OK')

const rules = {
  'eval(': /\beval\s*\(/g,
  'new Function': /\bnew\s+Function\b/g,
  '<web-view': /<\s*web-view\b/gi,
  requestPayment: /requestPayment/gi,
  'chat UI / model API indicators': /聊天|对话框|实时问答|发送消息|智能问答|\bchat\b|\/completions\b|\/v1\/(messages|responses)\b/gi,
  'public UGC indicators': /发帖|评论|社区|动态广场|公开发布|留言板|\b(forum|comments?|publish|feed)\b/gi,
}
const failures = []
for (const [label, pattern] of Object.entries(rules)) {
  let count = 0
  for (const [name, text] of files) {
    const n = text.match(pattern)?.length || 0
    count += n
    if (n) failures.push(name + ' ' + label)
  }
  console.log(label + ' = ' + count)
}
assert.equal(failures.length, 0, failures.join('\n'))

// This shell has exactly one paste field and one outbound request, both on CopyBridge.
const allowed = new Set(['view', 'text', 'slider', 'picker', 'button', 'textarea'])
const fields = []
const requests = []
for (const [name, text] of files) {
  if (name.endsWith('.wxml')) {
    for (const [, tag] of text.matchAll(/<\s*([\w-]+)/g)) {
      assert(allowed.has(tag), name + ': unexpected component ' + tag)
      if (tag === 'textarea') fields.push(name)
    }
  }
  if (name.endsWith('.js')) {
    for (const [, method] of text.matchAll(/\bwx\s*\.\s*(\w+)/g)) {
      assert(['request', 'setClipboardData'].includes(method), name + ': unexpected wx.' + method)
      if (method === 'request') requests.push(name)
    }
  }
}
assert.deepEqual(fields, ['pages/bridge/index.wxml'])
assert.deepEqual([...new Set(requests)], ['pages/bridge/index.js'])
assert.equal(requests.length, 2, 'CopyBridge should make exactly two wx.request calls (anonymous bootstrap + import)')
const bridge = files.get('pages/bridge/index.js')
assert(
  bridge.includes('/api/v1/auth/anonymous') &&
  bridge.includes('/api/v1/copy-bridge/') &&
  bridge.includes('/import') &&
  bridge.includes('raw_text') &&
  bridge.includes('setClipboardData'),
)
console.log('Native components OK, only CopyBridge has textarea and wx.request')
