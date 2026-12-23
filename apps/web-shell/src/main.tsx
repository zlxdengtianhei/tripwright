import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { App } from './App'
import { enterFromTelegram, telegramLaunch } from './hostAdapter'
import { detectLang } from './i18n'
import './styles.css'

const rootEl = document.getElementById('root')
const launch = telegramLaunch()
if (rootEl && launch) {
  // The site's own pages are the mini app. This page only signs in and hands over, so it needs no view.
  const zh = detectLang() === 'zh'
  rootEl.innerHTML = '<p class="shell"></p>'
  const line = rootEl.firstElementChild as HTMLElement
  line.textContent = zh ? '正在打开你的行程…' : 'Opening your trips…'
  enterFromTelegram(launch).then(next => window.location.replace(next), () => {
    line.setAttribute('role', 'alert')
    line.textContent = zh ? '没能用 Telegram 登录。请关掉这个窗口，再从机器人里打开一次。'
      : 'Telegram sign-in did not work. Close this window and open it from the bot again.'
  })
} else if (rootEl) {
  createRoot(rootEl).render(
    <StrictMode>
      <App />
    </StrictMode>,
  )
}
