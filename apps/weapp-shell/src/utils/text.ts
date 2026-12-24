/** Every sentence, as [Chinese, English], in the language WeChat is set to. */
export const lang: 'zh' | 'en' = wx.getAppBaseInfo().language.startsWith('zh') ? 'zh' : 'en'

const TEXT: Record<string, [string, string]> = {
  'trips.title': ['我的行程', 'My trips'],
  'trips.empty': ['这里还没有行程。', 'There are no trips here yet.'],
  'trips.link': ['接上网站账号', 'Connect your website account'],
  'trips.link.why': ['在 TripWright 网站上建过行程的，接上以后这里就能看、能改。', 'If you have trips on the TripWright website, connect it to read and change them here.'],
  'trips.setup': ['这个版本还没有填服务器地址，看不到行程。', 'This build has no server address yet, so it cannot show trips.'],
  'loading': ['正在打开…', 'Loading…'],
  'retry': ['再试一次', 'Try again'],
  'trip.version': ['第 {n} 版', 'Version {n}'],
  'trip.days': ['每天的安排', 'Day by day'],
  'trip.empty': ['还没有安排。', 'Nothing planned yet.'],
  'trip.wants': ['你提过的要求', 'What you asked for'],
  'trip.wants.none': ['还没有要求。', 'None yet.'],
  'trip.checks': ['还没核的事', 'Still to check'],
  'trip.change': ['改一改', 'Make a change'],
  'trip.kind.plan': ['加一条安排', 'Add to a day'],
  'trip.kind.want': ['记一条要求', 'Record a request'],
  'trip.day': ['哪一天', 'Day'],
  'trip.time': ['几点', 'Time'],
  'trip.say.plan': ['写一句话，例如：去听一场音乐会', 'One sentence, for example: go to a concert'],
  'trip.say.want': ['写一句话，例如：晚饭要有素食', 'One sentence, for example: dinner needs vegetarian options'],
  'trip.save': ['存下', 'Save'],
  'trip.saved': ['已存成第 {n} 版。', 'Saved as version {n}.'],
  'trip.bridge': ['拿去问别的 AI', 'Ask another AI'],
  'link.title': ['接上网站账号', 'Connect your website account'],
  'link.how': [
    '在浏览器里登录 TripWright 网站，点页面上方你的名字进账号页，在“再加一种登录方式”里点“加上微信小程序”，会看到 8 位连接码。填在这里。',
    'Sign in to the TripWright website in a browser and open your account page (your name at the top). Under “Add another way to sign in”, choose “Add the WeChat mini program”. Enter the 8-character code shown there.'],
  'link.code': ['连接码', 'Code'],
  'link.go': ['继续', 'Continue'],
  'link.whose': ['这个码来自「{name}」的网站账号。接上以后，这里的行程会并到那边，两边都能看、能改。', 'This code comes from {name}’s website account. Once connected, the trips here move there, and both sides can read and change them.'],
  'link.care': ['只有这个码是你自己刚在网站上拿到的，才点“接上”。别人发给你的码，不要用。', 'Choose “Connect” only if you just got this code on the website yourself. Never use a code someone sent you.'],
  'link.agree': ['接上', 'Connect'],
  'link.waiting': ['还差一步：回到「{name}」登录着的那个网页，确认是你本人。确认以后点下面的按钮。', 'One more step: go back to the web page where {name} is signed in and confirm that it is you. Then use the button below.'],
  'link.done': ['看我的行程', 'See my trips'],
  'bridge.title': ['问别的 AI', 'Ask another AI'],
  'bridge.copy': ['1. 复制行程要点', '1. Copy the main points'],
  'bridge.copy.how': ['复制以后，粘贴到你用的 AI 应用里问。复制的内容里不含密码、卡号和订单号。', 'Copy them, then paste into the AI app you use. Passwords, card numbers and order numbers are left out.'],
  'bridge.copy.go': ['复制', 'Copy'],
  'bridge.copied': ['已复制。', 'Copied.'],
  'bridge.paste': ['2. 贴回它的回答', '2. Paste the answer back'],
  'bridge.paste.eg': ['把整段回答贴在这里', 'Paste the whole answer here'],
  'bridge.paste.go': ['提交', 'Submit'],
  'bridge.received': ['收到了。行程还没有变：到网站的“互动视图”里逐条决定要不要。', 'Received. The trip has not changed: decide on each suggestion in the “Interactive view” on the website.'],
  'error.offline': ['没有连上服务器，请检查网络再试。', 'The server could not be reached. Check your connection and try again.'],
  'error.provider_rejected': ['微信这次没有让你登录，请再试一次。', 'WeChat did not sign you in this time. Please try again.'],
  'error.provider_unavailable': ['微信的登录服务暂时没有回应，请稍后再试。', 'WeChat’s sign-in is not responding. Please try again shortly.'],
  'error.wechat_auth_not_configured': ['这个网站还没有开通微信登录。', 'WeChat sign-in is not set up on this site yet.'],
  'error.trip_not_found': ['没有找到这趟行程。', 'This trip was not found.'],
  'error.privacy_blocked': ['没有存：里面像是有密码或密钥、银行卡号或证件号。连上的 AI 应用都会读到，请去掉再提交。', 'Not saved: this looks like it holds a password or key, a card number or an ID number. Every AI app you connect would read it. Remove it and submit again.'],
  'error.invalid_link_code': ['没有这个连接码。请对照网站上显示的再填一次。', 'There is no such code. Check it against the one on the website.'],
  'error.expired_link_code': ['这个连接码过期了。请在网站上重新拿一个。', 'This code has expired. Get a new one on the website.'],
  'error.link_code_consumed': ['这个连接码已经用过了。请在网站上重新拿一个。', 'This code was already used. Get a new one on the website.'],
  'error.link_same_account': ['已经接上了，不用再接。', 'This account is already connected.'],
  'error.rate_limited': ['操作太快了，请过一分钟再试。', 'Too many requests. Please wait a minute and try again.'],
  'error.other': ['没有成功，请再试一次。', 'That did not work. Please try again.'],
}

export function say(key: string, values: Record<string, string | number> = {}): string {
  const sentence = TEXT[key]?.[lang === 'zh' ? 0 : 1] ?? ''
  return sentence.replace(/\{(\w+)\}/g, (_, name) => String(values[name]))
}

/** The sentences a page's template shows, by the last part of their name. */
export function words(...keys: string[]): Record<string, string> {
  return Object.fromEntries(keys.map(key => [key.replace(/\W/g, '_'), say(key)]))
}

const WEEKDAYS = { zh: ['周日', '周一', '周二', '周三', '周四', '周五', '周六'], en: ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'] }
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']

/** A calendar date as people write it, the same way as on the website. */
export function dayLabel(value: string): string {
  const [year, month, day] = value.split('-').map(Number)
  if (!year || !month || !day) return value
  const weekday = WEEKDAYS[lang][new Date(Date.UTC(year, month - 1, day)).getUTCDay()]
  return lang === 'zh' ? `${month} 月 ${day} 日 ${weekday}` : `${weekday} ${day} ${MONTHS[month - 1]}`
}
