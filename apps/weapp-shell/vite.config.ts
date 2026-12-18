import { defineConfig } from 'weapp-vite/config'
import project from './project.config.json'
import { writeFileSync } from 'node:fs'

if (project.miniprogramRoot !== 'dist/') throw new Error('Expected miniprogramRoot dist/')
const apiBase = (process.env.VITE_API_BASE || '').replace(/\/+$/, '')
if (apiBase && !/^https:\/\/[a-z0-9.-]+(:\d+)?$/i.test(apiBase)) {
  throw new Error('VITE_API_BASE must be an HTTPS origin')
}

export default defineConfig({
  weapp: { srcRoot: 'src' },
  build: { outDir: 'dist' },
  define: { __API_BASE__: JSON.stringify(apiBase) },
  plugins: [{
    name: 'standalone-project',
    writeBundle() {
      // DevTools can import either the repository project or the dist directory.
      writeFileSync('dist/project.config.json', JSON.stringify({ ...project, miniprogramRoot: './' }))
    },
  }],
})
