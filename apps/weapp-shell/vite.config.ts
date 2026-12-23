import { defineConfig } from 'weapp-vite/config'
import project from './project.config.json'
import { writeFileSync } from 'node:fs'

if (project.miniprogramRoot !== 'dist/') throw new Error('Expected miniprogramRoot dist/')
const apiBase = (process.env.VITE_API_BASE || '').replace(/\/+$/, '')
// WeChat only talks to https; DevTools can be told to skip that check for a server on this computer.
if (apiBase && !/^(https:\/\/[a-z0-9.-]+|http:\/\/(127\.0\.0\.1|localhost))(:\d+)?$/i.test(apiBase)) {
  throw new Error('VITE_API_BASE must be an https origin, or http on this computer')
}
// Yours, not the repository's: without it the build opens in DevTools as a guest project.
const appid = process.env.WEAPP_APPID || project.appid
if (!/^(wx[0-9a-f]{16}|touristappid)$/.test(appid)) throw new Error('WEAPP_APPID must look like wx0123456789abcdef')

export default defineConfig({
  weapp: { srcRoot: 'src' },
  build: { outDir: 'dist' },
  define: { __API_BASE__: JSON.stringify(apiBase) },
  plugins: [{
    name: 'standalone-project',
    writeBundle() {
      // DevTools can import either the repository project or the dist directory.
      writeFileSync('dist/project.config.json', JSON.stringify({ ...project, appid, miniprogramRoot: './' }))
    },
  }],
})
