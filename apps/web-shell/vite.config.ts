import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// base '/app/': build output mounts directly under the backend test site's
// /app/ path (same-origin API calls work with zero extra config).
export default defineConfig({
  base: '/app/',
  plugins: [react()],
  build: {
    target: 'es2019',
    outDir: 'dist',
    emptyOutDir: true,
    sourcemap: false,
  },
})
