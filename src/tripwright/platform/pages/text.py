"""Every sentence of the server-rendered pages, as (Chinese, English).

Sentences may hold inline markup. Values passed to ``say`` are escaped, so a trip title or an app name cannot add any.
"""
from __future__ import annotations

from collections.abc import Callable
from datetime import date
from html import escape

from tripwright.platform.locale import LANGUAGES

Say = Callable[..., str]

TEXT: dict[str, tuple[str, str]] = {
    # Frame
    "nav.label": ("主导航", "Main"),
    "nav.trips": ("我的行程", "My trips"),
    "nav.connect": ("连接 AI 应用", "Connect an AI app"),
    "nav.example": ("示例行程", "Example trip"),
    "nav.sign_in": ("登录", "Sign in"),
    "nav.sign_out": ("退出", "Sign out"),
    "nav.skip": ("跳到正文", "Skip to content"),
    "lang.label": ("语言", "Language"),
    "foot.source": ("开源代码", "Source code"),
    "foot.privacy": ("隐私说明", "Privacy"),
    # Privacy: every sentence states what the code does. Change it together with the code.
    "privacy.title": ("隐私说明", "Privacy"),
    "privacy.lede": ("这个网站存什么、发给谁、怎样删。没有广告，也没有第三方统计。",
                     "What this site stores, who receives it, and how to delete it. No ads and no third-party analytics."),
    "privacy.account": ("账号", "Your account"),
    "privacy.account.note": (
        "用 GitHub 或 Google 登录时，我们存那个账号的编号和显示名（Google 没给名字时存邮箱）。我们拿不到你的密码，"
        "也不保存 GitHub 或 Google 发来的令牌。从 Telegram 打开时，我们存你的 Telegram 编号和显示名，不存用户名、头像和聊天。"
        "你发给机器人的话，看完就回，不保存。从微信小程序打开时，我们只存微信给这个小程序的你的编号，拿不到昵称和手机号。Cookie 只用来保持登录、完成登录和记住你选的语言。",
        "When you sign in with GitHub or Google, we store that account's id and display name (your email address when Google "
        "gives no name). We never see your password and do not keep the tokens GitHub or Google send. When you open the site "
        "from Telegram, we store your Telegram id and display name, not your username, photo or chats. Messages to the bot are "
        "answered and not kept. From the WeChat mini program we store only the id WeChat gives it for you; it tells us no name or "
        "phone number. Cookies only keep you "
        "signed in, complete a sign-in, and remember your language."),
    "privacy.trips": ("行程", "Your trips"),
    "privacy.trips.note": (
        "你和你连接的 AI 应用写进来的行程、要求和攻略，存在我们的服务器上，每次修改都留旧版本。只有你的账号，"
        "和你授权过的 AI 应用能读。",
        "The trips, requests and guides that you and your connected AI apps write are stored on our server, and every change "
        "keeps the earlier version. Only your account and the AI apps you approved can read them."),
    "privacy.ai": ("AI 应用", "AI apps"),
    "privacy.ai.note": (
        "你连接的 AI 应用（例如 Claude、ChatGPT）会读到你的行程，它怎样处理由它自己的条款决定。我们记下它的名字、网址和连上的时间。"
        "不想让它再读，就在“我的行程”页的“已连接的 AI 应用”里点“断开”，马上生效；它已经读到的内容，要在那个应用里删。",
        "An AI app you connect, such as Claude or ChatGPT, reads your trip and handles it under its own terms. We store its name, "
        "its web address and when it connected. To stop it, open “My trips” and choose “Disconnect” under “Connected AI apps”; "
        "this takes effect at once. What the app has already read must be deleted in that app."),
    "privacy.chat": ("对话", "Conversations"),
    "privacy.chat.note": (
        "为了让一段对话一直用同一趟行程，我们记下它用的是哪一趟。对话的编号只存散列值，180 天没用就删。",
        "To keep a conversation on one trip, we store which trip it is on. The conversation's id is kept only as a hash and "
        "deleted after 180 days without use."),
    "privacy.lookup": ("查询", "Lookups"),
    "privacy.lookup.note": (
        "查时区、天气和车次时，我们把地名、坐标、日期和站名发给 OpenStreetMap、Open-Meteo 和 Transitous；核对营业时间和票价时，"
        "会打开有关的公开网页。这些请求不带你的账号。",
        "To look up time zones, weather and connections, we send place names, coordinates, dates and stations to OpenStreetMap, "
        "Open-Meteo and Transitous. To check opening hours and fares, we open the public pages concerned. These requests do "
        "not carry your account."),
    "privacy.count": ("使用次数", "Usage counts"),
    "privacy.count.note": (
        "我们按天数每个账号用了几次，用来知道有多少人在用。不记网络地址、浏览器型号和内容，13 个月后不再保留。",
        "We count how often each account uses the site per day, to know how many people use it. We do not record network "
        "addresses, browser models or content in these counts, and drop them after 13 months."),
    "privacy.backup": ("备份", "Backups"),
    "privacy.backup.note": (
        "每晚做一次加密备份，只用来恢复网站。从网站上删掉的内容，旧备份里还会留着。",
        "An encrypted backup is made every night and used only to restore the site. Content deleted from the site remains in "
        "older backups."),
    "privacy.delete": ("删除与联系", "Deletion and contact"),
    "privacy.delete.note": (
        '网页上还没有自助删除账号。要删除账号和行程，请在 <a href="{url}">GitHub 上提一条</a>，不要写私人内容，'
        "我们会回复怎样确认是你本人。",
        'You cannot delete an account on the site yet. To have your account and trips deleted, <a href="{url}">open an issue '
        "on GitHub</a> without private details. We will reply with how to confirm that it is you."),
    "copy": ("复制", "Copy"),
    "copied": ("已复制", "Copied"),
    "address": ("连接网址", "Connection address"),
    # Visitor home
    "home.title": ("TripWright · 记得住你要求的旅行规划", "TripWright · trip planning that keeps what you asked for"),
    "home.h1": ("把你说过的，<br>带进每一次安排。", "Your preferences,<br>in every plan."),
    "home.lede": (
        "TripWright 替你保管一趟行程：提过的要求、定下的安排、攒下的攻略。你照常在 Claude、ChatGPT 里聊，"
        "它取出这一次用得上的要求，方案存下之前逐条核一遍。",
        "TripWright keeps a trip for you: what you asked for, what is settled, and the guides you saved. You keep "
        "talking in Claude or ChatGPT. It brings back the requests that apply and checks each plan against them "
        "before the plan is saved.",
    ),
    "home.start": ("登录，建一趟行程", "Sign in and start a trip"),
    "home.example": ("看示例行程", "See the example trip"),
    "home.day": ("示例行程里的一天", "One day of the example trip"),
    "home.sample": ("示例", "Example"),
    "home.checked": ("你提过的，逐条对上", "What you asked for, matched line by line"),
    "home.diff": ("和直接问 AI 有什么不同", "How it differs from asking an AI directly"),
    "home.diff.case": ("什么时候", "When"),
    "home.diff.plain": ("直接问", "Asking directly"),
    "home.diff.with": ("接上 TripWright", "With TripWright"),
    "home.diff.chat": ("换一个对话", "You open a new chat"),
    "home.diff.chat.plain": ("常常要把要求再讲一遍。", "You often explain your requests again."),
    "home.diff.chat.with": (
        "要求存在行程里，换对话、换应用都还在。",
        "Your requests are stored with the trip. A new chat, or another app, still has them.",
    ),
    "home.diff.plan": ("要一份新方案", "You ask for a new plan"),
    "home.diff.plan.plain": ("有没有照你的要求，得自己对。", "You compare it with your requests yourself."),
    "home.diff.plan.with": (
        "存之前逐条核。撞上必须守的事，或者订好的票，这次改动就不存，先问你。",
        "Each request is checked before the plan is saved. A change that breaks a must or a booked ticket is not "
        "saved; you are asked first.",
    ),
    "home.diff.shots": ("攒了一堆攻略截图", "You have a pile of guide screenshots"),
    "home.diff.shots.plain": ("留在那次聊天里，之后难找。", "They stay in that one chat and are hard to find later."),
    "home.diff.shots.with": (
        "你的 AI 应用把截图转写成文字，存进这趟行程的资料里，注明来自截图。以后的建议从这里找。",
        "Your AI app turns them into text and saves it with the trip, marked as coming from a screenshot. Later "
        "suggestions draw on it.",
    ),
    "home.diff.facts": ("问营业时间、车次", "You ask about opening hours or trains"),
    "home.diff.facts.plain": ("出处要自己追问。", "You have to ask where the answer came from."),
    "home.diff.facts.with": (
        "写明出处和查询的时间。没查到，就写没查到。",
        "The source and the time of the check are given. If nothing was found, it says so.",
    ),
    "home.how": ("怎样开始", "How to start"),
    "home.how.1": ("登录，建一趟行程", "Sign in and create a trip"),
    "home.how.1.note": (
        "写下去哪里、哪几天，再写几条要求。想让 AI 应用来建，就先做第 2 步。",
        "Say where, which days, and a few things that matter to you. To have an AI app create it, do step 2 first.",
    ),
    "home.how.2": ("把网址加进你的 AI 应用", "Add the address to your AI app"),
    "home.how.2.note": (
        'Claude、ChatGPT 等能添加 MCP 服务器的应用都可以。<a href="/connect">看各家步骤</a>',
        'This works in Claude, ChatGPT and other apps that accept an MCP server. <a href="/connect">See the steps for each app</a>',
    ),
    "home.how.3": ("照常说话", "Talk as usual"),
    "home.how.3.note": (
        "例如：“周四下午想休息，晚饭要有素食。”改动存下以后，打开网站就能看到。",
        "For example: “Keep Thursday afternoon free, and dinner needs vegetarian options.” Once a change is saved, you can see it on this site.",
    ),
    "home.self": ("也可以放在自己的机器上", "Or run it on your own machine"),
    "home.self.note": (
        'TripWright 是开源软件，可以自己部署一份，行程就存在你自己那里。<a href="{url}">看部署说明</a>',
        'TripWright is open source. Run your own copy and the trips stay with you. <a href="{url}">Read the setup guide</a>',
    ),
    "home.demos": ("还可以点开试试", "More to try"),
    # Connect
    "connect.title": ("连接你的 AI 应用", "Connect your AI app"),
    "connect.lede": (
        "加一次网址，之后在那个应用里说话，就能建行程、看行程、改行程。存下的都能在这个网站上看到。",
        "Add this address once. From then on you can create, read and change trips by talking in that app. Whatever is "
        "saved there also shows on this site.",
    ),
    "connect.once": (
        "第一次使用时，应用会打开这个网站请你登录，你点“允许”就连上了。不需要复制密钥。",
        "The first time, the app opens this site and asks you to sign in. Choose “Allow” and it is connected. There is no key to copy.",
    ),
    "connect.end": (
        "以后不想让它再用，在“我的行程”页点“断开”就行。",
        "To stop an app later, choose “Disconnect” on the “My trips” page.",
    ),
    "connect.claude": ("Claude（网页、桌面版）", "Claude (web and desktop)"),
    "connect.claude.1": ('打开 <a href="https://claude.ai/customize/connectors">连接器页面</a>，点 Add，再点 Add custom connector。',
                         'Open the <a href="https://claude.ai/customize/connectors">connectors page</a>. Choose Add, then Add custom connector.'),
    "connect.claude.2": ("粘贴上面的网址，点 Continue；Sign-in method 选 OAuth，再点 Add。",
                         "Paste the address above and choose Continue. Set Sign-in method to OAuth, then choose Add."),
    "connect.claude.3": ("点 Connect，在打开的页面里登录并允许。", "Choose Connect, then sign in and allow access on the page that opens."),
    "connect.chatgpt": ("ChatGPT（网页版）", "ChatGPT (web)"),
    "connect.chatgpt.1": ("打开 Plugins，点加号，再点 Add custom MCP server。", "Open Plugins, choose the plus button, then Add custom MCP server."),
    "connect.chatgpt.2": ("名称填 TripWright，Server URL 粘贴上面的网址，认证方式选 OAuth。",
                          "Name it TripWright, paste the address above as the Server URL, and choose OAuth for authentication."),
    "connect.chatgpt.3": ("看过风险提示后确认，点 Create as a plugin，再安装它。对话里输入 @ 选中 TripWright。",
                          "Read and accept the risk notice, choose Create as a plugin, then install it. In a chat, type @ and pick TripWright."),
    "connect.code": ("Claude Code 与 Codex", "Claude Code and Codex"),
    "connect.code.1": ("Claude Code：运行下面这行，再输入 <code>/mcp</code> 登录。", "Claude Code: run this line, then enter <code>/mcp</code> to sign in."),
    "connect.code.2": ("Codex：依次运行这两行。", "Codex: run these two lines."),
    "connect.say": ("连上以后可以这样说", "Things you can say"),
    "connect.say.0": ("用 TripWright 建一趟行程：2 月 10 日到 12 日去维也纳。", "Use TripWright to create a trip: Vienna, 10 to 12 February."),
    "connect.say.1": ("用 TripWright：我周四有哪些安排？", "Use TripWright: what is planned for Thursday?"),
    "connect.say.2": ("记住：每天九点半以后再出门。", "Remember: never leave before 9:30."),
    "connect.say.3": ("把周五上午换成一家博物馆，存之前核一下营业时间。", "Swap Friday morning for a museum, and check its opening hours before you save."),
    "connect.source": (
        '按钮名称以各家应用为准（2026 年 12 月核对）：<a href="{claude}">Claude 官方说明</a>、<a href="{openai}">ChatGPT 官方说明</a>。',
        'Button names follow each app (checked in December 2026): <a href="{claude}">Claude’s instructions</a>, <a href="{openai}">ChatGPT’s instructions</a>.',
    ),
    # Sign-in
    "login.title": ("登录", "Sign in"),
    "login.lede": (
        "登录后可以建行程、改行程、连接你的 AI 应用。你的行程只有你的账号能打开。",
        "Sign in to create trips, change them and connect your AI app. Only your account can open your trips.",
    ),
    "login.with": ("用 {name} 登录", "Continue with {name}"),
    "login.new": ("第一次登录会自动建好账号，不用另设密码。", "Your account is created the first time you sign in. There is no separate password."),
    "login.none": (
        "这个网站还没有开通登录。可以先看示例行程，或者自己部署一份。",
        "Sign-in is not available on this site yet. You can look at the example trip, or run your own copy.",
    ),
    "login.test": ("本机试用账号", "Test accounts on this computer"),
    "login.test.note": ("只在本机地址上出现，用来试用和测试。", "Shown only on a local address, for trying things out and for tests."),
    "login.test.as": ("以 {name} 登录", "Sign in as {name}"),
    "login.test.id": ("或者自己起一个账号名（小写字母、数字）", "Or choose an account name (lower-case letters, digits)"),
    "login.test.go": ("登录", "Sign in"),
    "login.error.access_denied": ("你在登录页面点了取消。想继续的话，再选一次。", "The sign-in was cancelled. Choose again to continue."),
    "login.error.invalid_state": (
        "这次登录已过期、用过了，或不是从这个浏览器开始的。请重新登录。",
        "This sign-in expired, was already used, or was started in another browser. Please sign in again.",
    ),
    "login.error.provider_unavailable": ("对方的登录服务暂时没有回应，请稍后再试。", "The sign-in service is not responding. Please try again shortly."),
    "login.error.invalid_id_token": ("对方返回的身份信息没通过核验，请重试。", "The identity that came back could not be verified. Please try again."),
    "login.error.email_unverified": (
        "这个账号的邮箱还没验证。请先去验证邮箱，再回来登录。",
        "The email on that account is not verified. Verify it there first, then sign in.",
    ),
    "login.error.identity_conflict": (
        "你选的那个账号已经能登录另一个 TripWright 账号，所以没有绑定，两边的行程都没有变。"
        "要用那边的行程：先退出，再用它登录。要绑到现在这个账号：换一个没在这里用过的账号。",
        "The account you chose already opens another TripWright account, so nothing was linked and no trips changed. "
        "To see the trips there, sign out and sign in with it. "
        "To link this account, choose one you have not used here.",
    ),
    "login.error.link_session_changed": (
        "绑定途中登录状态变了，没有绑定。请重新登录后再试。",
        "You were signed out or switched accounts while linking, so nothing was linked. Sign in and try again.",
    ),
    "login.error.unknown_provider": ("这里没有开通这种登录方式。", "This way to sign in is not available here."),
    "login.error.other": ("登录没有完成，请再试一次。", "Sign-in did not finish. Please try again."),
    # Passcodes
    "gate.title": ("这个网站需要口令", "This site needs a passcode"),
    "gate.lede": ("向给你网址的人要口令。", "Ask the person who gave you the address."),
    "gate.field": ("口令", "Passcode"),
    "gate.open": ("打开", "Open"),
    "share.title": ("这一页需要口令", "This page needs a passcode"),
    "share.lede": ("向分享这一页的人要口令。", "Ask the person who shared it with you."),
    # App permission
    "consent.title": ("允许 {client} 使用你的行程？", "Let {client} use your trips?"),
    "consent.who": ("当前登录的是 {user}。", "You are signed in as {user}."),
    "consent.back": ("选好以后会回到 {host}。", "After you choose, you return to {host}."),
    "consent.can": ("允许之后，它可以：", "If you allow it, this app can:"),
    "consent.scope.trip:read": ("读你的行程、要求和攒下的资料", "read your trips, requests and saved material"),
    "consent.scope.trip:write": ("改动行程，记下新的要求", "change your trips and record new requests"),
    "consent.care": (
        "只有你刚才在这个应用里点了连接，才选“允许”。",
        "Allow this only if you have just started the connection in that app yourself.",
    ),
    "consent.local": (
        "{client} 说它在你自己的这台设备上运行。网站核不了这一点：不是你刚刚打开的程序，就选“拒绝”。",
        "{client} says it runs on this device. This site cannot check that: if you did not just start it, choose “Deny”.",
    ),
    "consent.allow": ("允许", "Allow"),
    "consent.deny": ("拒绝", "Deny"),
    # Errors
    "error.title.404": ("没有找到这一页", "Page not found"),
    "error.404": ("网址可能写错了，或者这趟行程不在你现在登录的账号里。", "The address may be wrong, or the trip belongs to a different account from the one you are signed in to."),
    "error.title.403": ("这一步没有执行", "That did not go through"),
    "error.403": ("请求不是从这个网站发出的，或者你的账号没有这项权限。请回到首页再试。", "The request did not come from this site, or your account does not have permission. Go back to the home page and try again."),
    "error.title.410": ("这个链接已经失效", "This link no longer works"),
    "error.410": ("分享的人撤回了它，或者它过期了。", "The person who shared it withdrew it, or it has expired."),
    "error.title.429": ("操作太快了", "Too many requests"),
    "error.429": ("请过一分钟再试。", "Please wait a minute and try again."),
    "error.title.other": ("这一页暂时打不开", "This page cannot be opened right now"),
    "error.other": ("请稍后再试。", "Please try again later."),
    "error.home": ("回到首页", "Go to the home page"),
    # Trips
    "trips.title": ("我的行程", "My trips"),
    "trips.empty": (
        "还没有行程。在下面建一趟，或者先连上 AI 应用，在那里建，都行。",
        "No trips yet. Create one below, or connect an AI app first and create it there. Either works.",
    ),
    "trips.new": ("新建一趟行程", "Create a trip"),
    "trips.name": ("行程名称", "Trip name"),
    "trips.name.eg": ("例如：维也纳三日", "For example: Three days in Vienna"),
    "trips.start": ("哪天开始", "First day"),
    "trips.end": ("哪天结束", "Last day"),
    "trips.areas": ("去哪里（可不填，几个地方用逗号隔开）", "Where (optional; separate places with commas)"),
    "trips.areas.eg": ("例如：维也纳, 瓦豪河谷", "For example: Vienna, Wachau"),
    "trips.wants": ("有什么要求（可不填，一行写一条）", "What matters to you (optional; one per line)"),
    "trips.wants.eg": ("例如：每天九点半以后再出门", "For example: never leave before 9:30"),
    "trips.create": ("建好这趟行程", "Create this trip"),
    "trips.connect": (
        '想让 AI 帮你排？<a href="/connect">把 TripWright 加进 Claude 或 ChatGPT</a>，在那里说就行。',
        'Want an AI to do the planning? <a href="/connect">Add TripWright to Claude or ChatGPT</a> and tell it there.',
    ),
    # Connected AI apps
    "apps.title": ("已连接的 AI 应用", "Connected AI apps"),
    "apps.note": (
        "它们能看和改你的行程。名字是应用自己报的，认不准就看下面的网址。退出登录不会断开它们，要在这里断开。",
        "They can read and change your trips. Each app chooses its own name, so check the address under it. Signing out does not "
        "disconnect them; do that here.",
    ),
    "apps.on_device": ("在电脑上运行的程序", "A program on a computer"),
    "apps.since": ("{day}连上", "Connected {day}"),
    "apps.end": ("断开", "Disconnect"),
    "apps.end.which": ("断开 {app}", "Disconnect {app}"),
    "apps.ended": ("已断开。它现在读不到、也改不了你的行程。", "Disconnected. It can no longer read or change your trips."),
    "trips.sign_in": ("再加一种登录方式", "Add another way to sign in"),
    "trips.sign_in.why": ("加上以后，用哪一种登录都能看到同样的行程。", "After that, either way of signing in opens the same trips."),
    "trips.sign_in.add": ("加上 {provider}", "Add {provider}"),
    "trips.link.telegram": ("加上 Telegram", "Add Telegram"),
    "trips.link.wechat": ("加上微信小程序", "Add the WeChat mini program"),
    "trips.link.enter": ("用过网站？", "Used the website before?"),
    "trips.link.enter.note": (
        '网站上的行程还没有出现在这里。<a href="/auth/link">把网站账号接上</a>，两边就是同一批行程。',
        'Trips from the website do not show here yet. <a href="/auth/link">Connect your website account</a> and both have the same trips.'),
    # Joining two accounts: one side shows a code, the other enters it, the first agrees
    "link.enter.title": ("把网站账号接上", "Connect your website account"),
    "link.enter.how": (
        "在浏览器里登录这个网站，到“我的行程”最下面的“再加一种登录方式”，点这个应用的名字，会看到 8 位连接码。填在这里。",
        "Sign in to this website in a browser. At the bottom of “My trips”, under “Add another way to sign in”, choose this app. "
        "Enter the 8-character code shown there."),
    "link.enter.code": ("连接码", "Code"),
    "link.enter.go": ("继续", "Continue"),
    "link.offer.title": ("接到「{owner}」的账号？", "Connect to {owner}’s account?"),
    "link.offer.what": (
        "这个连接码来自「{owner}」的账号（登录方式：{ways}）。接上以后，你现在这个账号的行程会并到那边，两边都能看、能改。",
        "This code comes from {owner}’s account (signs in with {ways}). Once connected, the trips of the account you are using now move "
        "there, and both sides can read and change them."),
    "link.offer.care": (
        "只有这个码是你自己刚在网站上拿到的，才点“接上”。别人发给你的码，不要用。",
        "Choose “Connect” only if you just got this code on the website yourself. Never use a code someone sent you."),
    "link.offer.go": ("接上", "Connect"),
    "link.offer.no": ("不接", "Do not connect"),
    "link.sent.title": ("还差一步", "One more step"),
    "link.sent.what": ("回到「{owner}」登录着的那个网页，确认是你本人。确认以后，这里会自动打开你的行程。",
                       "Go back to the web page where {owner} is signed in and confirm that it is you. Your trips then open here."),
    "link.code.title": ("连接码", "Your code"),
    "link.code.telegram": ("在 Telegram 里打开这个网站的机器人，发送 /link，再填这个码。", "In Telegram, open this site’s bot, send /link and enter this code."),
    "link.code.telegram.open": (
        '在手机或电脑的 Telegram 里<a href="{url}">打开 @{bot}</a>，点“开始”，再点它回的按钮。要自己填的话，就填这个码。',
        '<a href="{url}">Open @{bot}</a> in Telegram, press Start, then the button it answers with. If it asks for a code, enter this one.'),
    "link.code.wechat": ("在微信里打开 TripWright 小程序，点“接上网站账号”，填这个码。", "Open the TripWright mini program in WeChat, choose “Connect your website account” and enter this code."),
    "link.code.then": ("填好以后，这一页会问你是不是本人。码 10 分钟内有效，只能用一次。不要发给别人。",
                       "This page then asks you to confirm. The code works once, for 10 minutes. Do not send it to anyone."),
    "link.confirm.title": ("是你本人吗？", "Is this you?"),
    "link.confirm.what": (
        "{app} 账号「{name}」填了你的连接码。确认以后，它能打开你这个账号，它的行程也会并进来。",
        "The {app} account “{name}” entered your code. If you confirm, it can open this account, and its trips move here."),
    "link.confirm.care": ("不是你的账号，就点“不是我”，什么都不会变。", "If it is not yours, choose “Not me” and nothing changes."),
    "link.confirm.go": ("是我，接上", "Yes, connect it"),
    "link.confirm.no": ("不是我", "Not me"),
    "link.way.github": ("GitHub", "GitHub"),
    "link.way.google": ("Google", "Google"),
    "link.way.telegram": ("Telegram", "Telegram"),
    "link.way.wechat": ("微信", "WeChat"),
    "link.way.other": ("网站", "website"),
    "link.error.invalid_link_code": ("没有这个连接码。请对照网站上显示的再填一次。", "There is no such code. Check it against the one on the website."),
    "link.error.expired_link_code": ("这个连接码过期了。请在网站上重新拿一个。", "This code has expired. Get a new one on the website."),
    "link.error.link_code_consumed": ("这个连接码已经用过了。请在网站上重新拿一个。", "This code was already used. Get a new one on the website."),
    "link.error.link_same_account": ("这个码就是你现在这个账号的，不用再接。", "This code belongs to the account you are using now. There is nothing to connect."),
    "link.error.other": ("没有接上，两边都没有变。请重新拿一个连接码再试。", "Nothing was connected and nothing changed. Get a new code and try again."),
    # The bot in Telegram
    "bot.about": ("记得住你要求的旅行规划：打开就能看行程、改行程。", "Trip planning that keeps what you asked for. Open it to read and change your trips."),
    "bot.description": (
        "TripWright 替你保管一趟行程：提过的要求、定下的安排、还没核的事。\n\n点左下角的按钮就能看、能改，不用另外登录。"
        "在网站上用过的，发送 /link 把两边接起来。",
        "TripWright keeps a trip for you: what you asked for, what is planned and what is still to check.\n\n"
        "Use the button at the bottom left to read and change it. There is no separate sign-in. If you already use the website, send "
        "/link to connect the two."),
    "bot.command.trips": ("打开我的行程", "Open my trips"),
    "bot.command.link": ("接上网站账号", "Connect my website account"),
    "bot.trips": ("你的行程在这里，点开就能看、能改。要和 AI 商量安排，请用网站上“连接 AI 应用”的办法；这里不聊天。",
                  "Your trips are here. Open them to read and change. To plan with an AI, see “Connect an AI app” on the website; this bot does not chat."),
    "bot.trips.open": ("打开我的行程", "Open my trips"),
    "bot.link": ("点下面的按钮，把网站账号接上。", "Use the button below to connect your website account."),
    "bot.link.open": ("接上网站账号", "Connect my account"),
    "trip.days": ("{n} 天", "{n} days"),
    "trip.day": ("1 天", "1 day"),
    "trip.version": ("第 {n} 版", "Version {n}"),
    "trip.plan": ("每天的安排", "Day by day"),
    "trip.empty_day": ("还没有安排。", "Nothing planned yet."),
    "trip.wants": ("你提过的要求", "What you asked for"),
    "trip.wants.none": ("还没有要求。记下来的每一条，以后出方案都会拿来核。", "None yet. Every request you record is checked against each later plan."),
    "trip.carried": ("上一趟说过的，这趟还算数吗？", "You said this on an earlier trip. Does it still hold?"),
    "trip.carried.keep": ("照用", "Yes"),
    "trip.carried.leave": ("这趟不用", "Not this time"),
    "trip.unsaved": (
        "还没有存下的方案。在 AI 应用里接着说，存下第一版以后，这里就能看到。",
        "No plan is saved yet. Continue in your AI app; the first saved version shows here.",
    ),
    "trip.zone.unknown": (
        "没认出这趟去哪里，时间先按 UTC 算。在连好的 AI 应用里说一声目的地和当地时区，就能改过来。",
        "The place of this trip was not recognized, so times are read as UTC for now. Tell your connected AI app where you are going and its time zone to correct this.",
    ),
    "trip.want.met": ("用在", "used at"),
    "trip.want.traded": ("这一版让步了：{reason}", "Given up in this version: {reason}"),
    "trip.checks": ("还没核的事", "Still to check"),
    "trip.pages": ("其他看法", "Other views"),
    "trip.app": ("互动视图", "Interactive view"),
    "trip.change": ("改一改", "Make a change"),
    "trip.add": ("加一条安排", "Add to a day"),
    "trip.add.day": ("哪一天", "Day"),
    "trip.add.time": ("几点", "Time"),
    "trip.add.what": ("做什么，写一句话", "What, in one sentence"),
    "trip.add.eg": ("例如：去听一场音乐会", "For example: go to a concert"),
    "trip.add.go": ("加上", "Add"),
    "trip.want": ("记一条要求", "Record a request"),
    "trip.want.what": ("想要什么，或不想要什么", "What you want, or do not want"),
    "trip.want.eg": ("例如：晚饭要有素食", "For example: dinner needs vegetarian options"),
    "trip.want.go": ("记下", "Record"),
    "trip.drop": ("去掉一条安排", "Remove from the plan"),
    "trip.drop.what": ("哪一条", "Which one"),
    "trip.drop.go": ("去掉", "Remove"),
    "trip.more": (
        '要重排一天、换掉一处或查营业时间，在<a href="/connect">连好的 AI 应用</a>里说一句就行。',
        'To rearrange a day, swap a place or check opening hours, just say so in <a href="/connect">a connected AI app</a>.',
    ),
    "trip.back": ("我的行程", "My trips"),
    "form.error.privacy_blocked": (
        "没有存：里面像是有密码或密钥、银行卡号或证件号。行程用不到它们，连上的 AI 应用却都会读到。去掉那一段再提交；门禁码和订单号可以写。",
        "Not saved: this looks like it holds a password or key, a card number or an ID number. The trip does not need it, and every AI app you connect would read it. Remove that part and submit again; door codes and booking numbers are fine.",
    ),
    "form.error.too_long": ("没有存：一条最多 1000 字，新建时最多写 20 条要求。请拆短再提交。", "Not saved: a line can have at most 1,000 characters, and a new trip at most 20 requests. Please shorten it and submit again."),
    "form.error.unreadable": ("没有存：里面有存不了的特殊字符。请重新输入那一段再提交。", "Not saved: the text holds special characters that cannot be stored. Please type that part again and submit."),
    "form.error.time_taken": ("没有存：那段时间已经有安排了。换一个时间再加。", "Not saved: something is already planned at that time. Choose another time."),
    "form.error.time_taken.by": ("没有存：{when} 已经有“{what}”。改到 {free} 可以。", "Not saved: “{what}” is already planned for {when}. {free} would work."),
    "form.error.time_taken.full": (
        "没有存：{when} 已经有“{what}”，这一天也没有别的空档。换一天，或先去掉一条。",
        "Not saved: “{what}” is already planned for {when}, and the day has no other room. Choose another day, or remove something first."),
    "form.error.day_full": ("没有存：这一天排满了。换一天，或先去掉一条。", "Not saved: this day is full. Choose another day, or remove something first."),
    "form.error.refused": ("没有存：这一改和行程里已经定下的内容对不上。行程没有变。", "Not saved: this change does not fit what is already settled in the trip. The trip is unchanged."),
    "form.error.invalid_title": ("请写一个行程名称。", "Please enter a trip name."),
    "form.error.invalid_dates": ("请检查日期：结束不能早于开始，一趟最长 31 天。", "Please check the dates: the last day cannot come before the first, and a trip can have at most 31 days."),
    "form.error.invalid_instruction": ("请写一句话，最多 1000 字。", "Please write a sentence of at most 1,000 characters."),
    "form.error.invalid_time": ("请写几点，例如 14:30。", "Please enter a time, for example 14:30."),
    "form.error.other": ("没有存下来，行程还是原样。请改一下再提交。", "Not saved; the trip is unchanged. Please adjust it and submit again."),
    # Example and private overview
    "example.note": (
        "这是一趟虚构的行程，人物、场馆和活动都是编的。登录以后，你的行程就长这样。",
        "This trip is fictional: the people, venues and events are made up. After you sign in, your own trips look like this.",
    ),
    "overview.lock": ("重新锁上", "Lock again"),
    "overview.note": ("只有知道口令的人能看。", "Only people with the passcode can see this."),
    "overview.open": ("打开互动视图", "Open the interactive view"),
}

_WEEKDAYS = {"zh": "周一 周二 周三 周四 周五 周六 周日".split(), "en": "Mon Tue Wed Thu Fri Sat Sun".split()}
_MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()


def speaker(lang: str) -> Say:
    column = LANGUAGES.index(lang)

    def say(key: str, **values: object) -> str:
        sentence = TEXT[key][column]
        return sentence.format(**{name: escape(str(value)) for name, value in values.items()}) if values else sentence

    return say


def day_label(value: str, lang: str) -> str:
    """A calendar date as people write it, or the text itself when it is not a date."""
    try:
        day = date.fromisoformat(value)
    except (TypeError, ValueError):
        return str(value or "")
    weekday = _WEEKDAYS[lang][day.weekday()]
    return f"{day.month} 月 {day.day} 日 {weekday}" if lang == "zh" else f"{weekday} {day.day} {_MONTHS[day.month - 1]}"


def date_span(start: str, end: str, lang: str) -> str:
    try:
        first, last = date.fromisoformat(start), date.fromisoformat(end)
    except (TypeError, ValueError):
        return ""
    if lang == "zh":
        head = f"{first.year} 年 {first.month} 月 {first.day} 日"
        if first == last:
            return head
        year = f"{last.year} 年 " if last.year != first.year else ""
        month = f"{last.month} 月 " if (last.year, last.month) != (first.year, first.month) else ""
        return f"{head}至 {year}{month}{last.day} 日"
    tail = f"{last.day} {_MONTHS[last.month - 1]} {last.year}"
    if first == last:
        return tail
    if (first.year, first.month) == (last.year, last.month):
        return f"{first.day}–{tail}"
    year = f" {first.year}" if first.year != last.year else ""
    return f"{first.day} {_MONTHS[first.month - 1]}{year} – {tail}"


def refusal(code: str, facts: dict, lang: str) -> str:
    """Why a form was not saved, as plain text; a page escapes it."""
    key, facts = f"form.error.{code}", dict(facts)
    if code == "time_taken" and facts:
        free = facts.pop("free")
        key += ".by" if free else ".full"
        facts["free"] = ("、" if lang == "zh" else " or ").join(free)
    return TEXT.get(key, TEXT["form.error.other"])[0 if lang == "zh" else 1].format(**facts)
