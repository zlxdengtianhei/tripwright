"""Every sentence of the server-rendered pages, as (Chinese, English).

Sentences may hold inline markup. Values passed to ``say`` are escaped, so a trip title or an app name cannot add any.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import date
from html import escape

from tripwright.platform.locale import LANGUAGES

Say = Callable[..., str]

TEXT: dict[str, tuple[str, str]] = {
    # Frame
    "nav.label": ("主导航", "Main"),
    "nav.trips": ("主页", "Home"),
    "nav.connect": ("连接 AI 应用", "Connect an AI app"),
    "nav.example": ("示例行程", "Example trip"),
    "nav.sign_in": ("登录", "Sign in"),
    "nav.sign_out": ("退出", "Sign out"),
    "nav.account": ("{name}：账号", "{name}: your account"),
    "nav.account.unnamed": ("账号", "Account"),
    "nav.skip": ("跳到正文", "Skip to content"),
    "lang.label": ("语言", "Language"),
    "theme.label": ("亮暗外观", "Appearance"),
    "theme.to.dark": ("切换到暗色", "Switch to dark"),
    "theme.to.light": ("切换到亮色", "Switch to light"),
    "theme.to.auto": ("跟随系统亮暗", "Follow device appearance"),
    "foot.source": ("开源代码", "Source code"),
    "foot.privacy": ("隐私说明", "Privacy"),
    "foot.apps": ("在 Claude、ChatGPT 里用", "Use it in Claude or ChatGPT"),
    # Privacy: every sentence states what the code does. Change it together with the code.
    "privacy.title": ("隐私说明", "Privacy"),
    "privacy.lede": ("这个网站存什么、发给谁、怎样删。没有广告，也没有第三方统计。",
                     "What this site stores, who receives it, and how to delete it. No ads and no third-party analytics."),
    "privacy.account": ("账号", "Your account"),
    "privacy.account.note": (
        "用 Google 登录时，我们只向 Google 要那个账号的编号，存的也只有它，拿不到你的名字和邮箱。用 GitHub 登录时，我们存那个账号的编号和显示名。"
        "我们拿不到你的密码，也不保存 GitHub 或 Google 发来的令牌。"
        "从 Telegram 打开时，我们存你的 Telegram 编号和显示名，不存用户名、头像和聊天。"
        "你发给机器人的话，看完就回，不保存。从微信小程序打开时，我们只存微信给这个小程序的你的编号，拿不到昵称和手机号。Cookie 用来保持登录、完成登录、记住你选的语言和亮暗外观选择。",
        "When you sign in with Google, we ask Google only for that account's id and store only that; we do not get your name or "
        "email address. When you sign in with GitHub, we store that account's id and display name. We never see your password and "
        "do not keep the tokens GitHub or Google send. When you open the site "
        "from Telegram, we store your Telegram id and display name, not your username, photo or chats. Messages to the bot are "
        "answered and not kept. From the WeChat mini program we store only the id WeChat gives it for you; it tells us no name or "
        "phone number. Cookies keep you "
        "signed in, complete a sign-in, and remember your language and light/dark appearance choice."),
    "privacy.account.email": (
        "用邮箱登录时，我们存这个邮箱地址，只用来认出你的账号和发验证码。邮件经 {mail_server} 发出，它会看到这个地址和那封邮件。"
        "验证码只存打乱后的值，10 分钟后作废。为了限制发送的次数，打乱后的邮箱和网络地址留一天。",
        " When you sign in by email, we store the address, only to recognize your account and to send sign-in codes. The emails go out "
        "through {mail_server}, which sees the address and that email. Of a code we store only a scrambled form, and it works for 10 "
        "minutes. To limit how many emails are sent, we keep a scrambled form of the address and of your network address for one day."),
    "privacy.trips": ("行程", "Your trips"),
    "privacy.trips.note": (
        "你和你连接的 AI 应用写进来的行程、要求和攻略，存在我们的服务器上，每次修改都留旧版本。在网站上只有你的账号，"
        "和你授权过的 AI 应用能读；维护服务器的人在技术上能打开数据库。",
        "The trips, requests and guides that you and your connected AI apps write are stored on our server, and every change "
        "keeps the earlier version. On the site, only your account and the AI apps you approved can read them; whoever maintains "
        "the server is technically able to open the database."),
    "privacy.ai": ("AI 应用", "AI apps"),
    "privacy.ai.note": (
        "你连接的 AI 应用（例如 Claude、ChatGPT）会读到你的行程，它怎样处理由它自己的条款决定。我们记下它的名字、网址和连上的时间。"
        "不想让它再读，就在账号页（点页面上方你的名字）的“已连接的 AI 应用”里点“断开”，马上生效；它已经读到的内容，要在那个应用里删。",
        "An AI app you connect, such as Claude or ChatGPT, reads your trip and handles it under its own terms. We store its name, "
        "its web address and when it connected. To stop it, open your account page (your name at the top) and choose “Disconnect” "
        "under “Connected AI apps”; this takes effect at once. What the app has already read must be deleted in that app."),
    "privacy.model": ("在本站用一句话改行程", "Changing a trip in one sentence here"),
    "privacy.model.note": (
        "你在行程页写一句话让模型改时，我们把那句话和这趟行程发给 {company}：名称、日期、时区、每天的地区、安排和备注、存下的地点、"
        "预订的名称、日期和状态、你提过的要求；同行的人不止一位时，还有他们的名字。你的账号、联系方式、预订和地点里单独记的价格，还有别的行程不发；"
        "程序会找像密码、卡号、证件号、门禁码和订单号的文字：行程里的，那一段不发；你那句话里的，整句不发。它认不全，常见的写法也可能漏掉。"
        "所以请当作你写进行程的文字都会发给 {company}，密码、卡号和证件号不要写进来。不想发，就不用这一栏，行程照样可以自己动手改。需要查天气或车次时，模型给出的地名和日期照下面“查询”一节发出。"
        "没采用的改动只留在内存里，最多一天。为了守住每天的额度，我们记你当天写了几句、用模型花了多少，之后几天内删掉。",
        "When you write a sentence on a trip page for the model, we send that sentence and this trip to {company}: its name, dates "
        "and time zone, the area, stops and notes of each day, saved places, the name, date and status of bookings, and what you asked for "
        "before; with more than one traveler, also their names. We do not send your account, contacts, the prices kept with bookings and places, or other trips. The site "
        "looks for text that resembles a password, a card, ID or booking number, or a door code. In the trip, that piece is left out; in your "
        "sentence, the whole sentence is not sent. It does not catch everything, and can miss common ways of writing them. So assume that "
        "whatever you write in a trip is sent to {company}, and keep passwords, card numbers and ID numbers out of it. If you do not want this, "
        "leave this box unused; you can still edit the trip yourself. When the model needs weather or a "
        "connection, the places and dates it names are sent as “Lookups” below describes. A change you do not accept stays in memory "
        "only, for at most a day. To keep to the daily limits we count your sentences of the day and what the model cost, and "
        "delete that within days. "),
    "privacy.guides": ("上传的攻略", "Uploaded guides"),
    "privacy.guides.note": (
        "你上传的图片、文件和贴的文字，会发给 Google 的 Gemini，由它抄下文字、认出地点；不带你的账号。你贴一个链接，我们的服务器会打开那个网页，也不带你的账号。"
        "程序会找像密码、卡号、证件号的文字，存下的文字里去掉那一行。它认不全，图片也照样发出，缩小图里还看得见，所以截图里有这些的，先裁掉再传。"
        "原文件拆开后就删，最多留一天。缩小图和抄下的文字留到你删掉那一页、那趟行程或账号；照片里的拍摄地点和时间不留。缩小图不进备份。"
        "单独删一页后，AI 应用以前查过的引文还在这趟行程的记录里，删行程时一起清掉。",
        "The pictures, files and text you upload are sent to Google’s Gemini, which copies the words and marks the places. Your account is not "
        "sent. When you paste a link, our server opens that page, also without your account. The site looks for text that resembles a password, "
        "a card or an ID number and leaves that line out of the words it stores. It does not catch everything, and the picture is sent and kept "
        "as it is, so crop such things before you upload. The original is deleted once it is unpacked, after a day at the latest. A smaller "
        "copy of each picture and the copied words stay until you delete that page, the trip or your account; the place and time a phone writes "
        "into a photo are not kept. The smaller copies are not in the backups. After you delete a single page, what an AI app looked up from it "
        "before stays in the records of the trip and goes with the trip. "),
    "privacy.plans": ("让网站排好整趟行程", "Having the site plan a whole trip"),
    "privacy.plans.note": (
        "你点“排行程”时，我们把这趟行程的名称、日期和地区、你提过的要求、已有的安排，和从你传的攻略里认出的地点与原句，发给 Google 的 Gemini；"
        "同行的人不止一位时，还有他们的名字。你的账号不发。程序会找像密码、卡号、证件号、门禁码和订单号的文字，有的那一条不发；它认不全，常见的写法也可能漏掉。",
        "When you have the site plan a trip, we send its name, dates and areas, what you asked for, what is already planned, and the places and "
        "sentences found in the guides you uploaded to Google’s Gemini; with more than one traveler, also their names. Your account is not sent. "
        "The site looks for text that resembles a password, a card, ID or booking number or a door code, and leaves out the entry that holds it. "
        "It cannot recognize every one, and can miss common forms. "),
    "privacy.plans.places": (
        "攻略和安排里的地名和城市会发给 komoot 的 Photon 和 OpenStreetMap 查位置，不带是谁查的。地名是程序从文字里认的，认错的时候，发出去的会是你写的几个字，例如“和姑姑去的博物馆”。像门禁码、电话、网址的，还有长句，不发。"
        "查到的地名、城市和坐标存下来给所有行程共用，不记是谁的，删行程时不删。",
        " To find places on the map, we send their names and cities to komoot’s Photon and to OpenStreetMap, without saying who asks. The site picks the names out of the text. When it picks wrongly, it sends a few words of yours, such as “museum with my aunt”. It does not send long sentences or anything that looks like a door code, a phone number or a web address. The name, "
        "the city and the position are kept and used for every trip. They do not say whose they were, and stay when a trip is deleted."),
    "privacy.plans.count": (
        "免费的次数按登录方式数：我们记每种登录方式用掉了几次，存的是打乱后的值。删掉账号以后再留 30 天，免得删号重来又从头算。"
        "为了挡住反复注册，还数同一个浏览器 30 天里、同一个网络一天里排了几趟：浏览器靠一个 30 天的 Cookie 认，里面只有一个随机数；"
        "这两样存的也是打乱后的值，到期就删。",
        "Free use is counted by how you sign in: for each way to sign in we store how often it was used, under a scrambled form of it. After you "
        "delete your account this stays for 30 days, so that deleting it does not start the count again. To stop repeated sign-ups we also count "
        "the plans made from one browser in 30 days and from one network in a day. A cookie that holds only a random number tells the browser for "
        "30 days. These two are stored in a scrambled form as well, and deleted when their time is over."),
    "privacy.kept.anthropic": (
        "Anthropic 说明，它在 30 天内自动删掉收到的内容和回答；被它的安全系统判为违反使用政策的，内容最长留 2 年，判定的分数最长留 7 年；为执行这项政策或法律要求的，可能更久。<a href=\"https://privacy.claude.com/zh-CN/articles/7996866\">它的说明</a>",
        "Anthropic states that it deletes what it receives and its answers within 30 days. What its safety "
        "systems flag as breaking its usage policy it keeps for up to 2 years, and the scores of that check for up to 7; it may keep "
        "longer what enforcing that policy or the law requires. "
        "<a href=\"https://privacy.claude.com/en/articles/7996866\">Its statement</a>"),
    "privacy.kept.vertex": (
        "Google 说明，它不用这些内容训练模型；为了答得快，可能<a href=\"https://docs.cloud.google.com/gemini/platform/resources/zero-data-retention\">缓存</a>最长 24 小时；"
        "自动检查觉得可疑的，可能留最长 90 天，用来<a href=\"https://docs.cloud.google.com/gemini/platform/models/safety/abuse-monitoring\">查是否违规</a>，它授权的员工可能会看。",
        "Google states that it does not train models on this content and that it may "
        "<a href=\"https://docs.cloud.google.com/gemini/platform/resources/zero-data-retention\">cache</a> it for up to 24 hours to answer faster. "
        "What its automated checks find suspicious it may keep for up to 90 days "
        "<a href=\"https://docs.cloud.google.com/gemini/platform/models/safety/abuse-monitoring\">to look into abuse</a>, and employees it authorizes may read that."),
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
    "privacy.map": ("页面地图", "Maps on the page"),
    "privacy.map.note": (
        "页面上的地图底图由浏览器向 OpenStreetMap 德国瓦片服务（tile.openstreetmap.de）请求公开街道瓦片；对方会收到常规网络信息（如 IP 地址、来源页面和地图块编号），不会收到你的账号、文字或行程内容。",
        "The map basemap on the page is requested by your browser from the OpenStreetMap Germany tile service "
        "(tile.openstreetmap.de) as public street tiles; that service receives ordinary network information such as your IP "
        "address, the referring page and the tile numbers, but not your account, text or trip content."),
    "privacy.count": ("使用次数", "Usage counts"),
    "privacy.count.note": (
        "我们按天数每个账号用了几次，用来知道有多少人在用。不记网络地址、浏览器型号和内容，13 个月后不再保留。",
        "We count how often each account uses the site per day, to know how many people use it. We do not record network "
        "addresses, browser models or content in these counts, and drop them after 13 months."),
    "privacy.log": ("服务器日志", "Server logs"),
    "privacy.log.note": (
        "网站不记谁在什么时候打开了哪一页。出错时只记错误的种类和出错的程序位置，不记你写的内容。请求先经过 Cloudflare 再到我们的服务器，"
        "它会看到你的网络地址和请求内容，照它自己的<a href=\"https://www.cloudflare.com/privacypolicy/\">隐私政策</a>处理。",
        "The site does not record who opened which page and when. When something fails, we log the kind of error and where in "
        "the program it happened, not what you wrote. Requests pass through Cloudflare on the way to our server; it sees your network address and the request, and handles them under its "
        "own <a href=\"https://www.cloudflare.com/privacypolicy/\">privacy policy</a>."),
    "privacy.backup": ("备份", "Backups"),
    "privacy.backup.note": (
        "每晚做一次加密备份，只用来恢复网站。从网站上删掉的内容，旧备份里还会留着，30 天内清掉。",
        "An encrypted backup is made every night and used only to restore the site. Content deleted from the site remains in "
        "older backups and is gone from them within 30 days."),
    "privacy.delete": ("删除与联系", "Deletion and contact"),
    "privacy.delete.note": (
        '删一趟行程：打开它，点页面最下面的“删除行程”。行程会先移到主页底部“最近删除的行程”，可以随时恢复；点“彻底删除”，或者删掉账号，才会立刻从现行数据库永久清除（备份按 30 天保留）。删账号：在账号页（点页面上方你的名字）最下面点“删除账号”。'
        "万一有内容没清掉，页面会告诉你，服务器每小时再清一次，直到清完。"
        "彻底删除一趟行程或删账号时，会删掉它的所有版本、你说过的话、要求、页面、上传的攻略和贴进来的外部回复。删账号，会删掉全部行程（含最近删除中的）、登录方式、和 AI 应用的连接，这些应用也马上读不到你的行程。当天让模型花了多少钱，按打乱后的登录方式再留两天，免得删号重来又从头算。已经从一趟行程带到别的行程里的要求，跟着那些行程走。旧备份里还会留着，30 天内清掉。AI 应用已经读走的内容，要在那个应用里删。",
        'To delete a trip, open it and choose “Delete trip” at the bottom of the page. The trip first moves to “Recently deleted trips” at the bottom of your home page, and you can restore it at any time; only “Delete forever”, or deleting your account, clears it permanently from the live database at once (backups are kept for 30 days). To delete your account, choose '
        "“Delete account” at the bottom of your account page (your name at the top). If something could not "
        "be cleared, the page says so and the server tries again every hour until all is gone. Deleting a trip forever or deleting your account removes all its "
        "versions, what you said, requests, pages, uploaded guides and pasted replies. Deleting your account removes all trips (including those in Recently deleted), ways to sign in and connections to AI apps; those apps can no longer read your trips. What the model cost that day is kept for two more days under a scrambled form of how you signed in, so that deleting the account does not start the count again. Requests "
        "already carried from one trip into another stay with the other one. Older backups "
        "keep a copy for up to 30 days. What an AI app has already read must be deleted in that app."),
    "privacy.contact.email": (
        '有别的问题，写信到 <a href="mailto:{email}">{email}</a>。',
        'For anything else, write to <a href="mailto:{email}">{email}</a>.'),
    "privacy.contact.issue": (
        '有别的问题，请在 <a href="{url}">GitHub 上提一条</a>，不要写私人内容。',
        'For anything else, <a href="{url}">open an issue on GitHub</a> without private details.'),
    "copy": ("复制", "Copy"),
    "copied": ("已复制", "Copied"),
    "address": ("连接网址", "Connection address"),
    # Visitor home
    "home.title": ("TripWright 旅行计划", "TripWright trip planner"),
    "home.h1": ("用攻略截图排一趟行程", "Plan a trip from the guides you saved"),
    "home.lede": (
        "填好城市和日期就能排，攻略以后再传也行",
        "All it needs is the cities and the dates. You can add your guides later."),
    "home.lede.alone": (
        "填好城市和日期就能排，攻略以后再传也行",
        "All it needs is the cities and the dates. You can add your guides later."),
    "home.lede.sentence": (
        "填好城市和日期就能排，攻略以后再传也行",
        "All it needs is the cities and the dates. You can add your guides later."),
    "home.start": ("开始规划", "Start planning"),
    "home.example": ("看完整行程", "See the whole trip"),
    "home.day": ("示例行程里的一天", "One day of the example trip"),
    "home.sample": ("示例", "Example"),
    "home.sample.want": ("你说『留一个下午休息』", "You said “Keep Thursday afternoon free”"),
    "home.change": (
        "你说『周四下午留空』 → 周四 13:00 留空 → 查看改动，点『采用改动』才保存；每改一次留一版，随时切回任意版本",
        "You say “Keep Thursday afternoon free” → Thursday 13:00 stays free → Review the change; it is saved only when you choose “Accept change”, and every change saves a version you can switch back to"),
    "home.change.link": ("看周四的安排", "See Thursday"),
    "home.preview.say": ("写一句话：『把下午留空，别排活动。』", "Say one sentence: “Keep the afternoon free.”"),
    "home.preview.before": ("13:00 旧城步行", "13:00 Walk through the old town"),
    "home.preview.after": ("13:00 下午留空", "13:00 Afternoon free"),
    "home.preview.note": ("先看改前改后，点“采用”才保存", "See before and after; it is saved only when you choose Accept"),
    "home.checked": ("你提过的，逐条对上", "What you asked for, matched line by line"),
    "home.diff": ("和直接问 AI 有什么不同", "How it differs from asking an AI directly"),
    "home.diff.case": ("什么时候", "When"),
    "home.diff.plain": ("直接问", "Asking directly"),
    "home.diff.with": ("接上 TripWright", "With TripWright"),
    "home.diff.with.alone": ("用 TripWright", "With TripWright"),
    "home.diff.chat": ("换一个对话", "You open a new chat"),
    "home.diff.chat.plain": ("常常要把要求再讲一遍。", "You often explain your requests again."),
    "home.diff.chat.with": (
        "要求存在行程里，换对话、换应用都还在。",
        "Your requests are stored with the trip. A new chat, or another app, still has them.",
    ),
    "home.diff.chat.with.alone": (
        "要求存在行程里，下次打开还在。", "Your requests are stored with the trip. They are there the next time you open it."),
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
    "home.diff.facts.alone": ("碰上没核过的营业时间、票价", "Opening hours or prices nobody has checked"),
    "home.diff.facts.with.alone": (
        "改之前列出来，提醒你自己去核。", "They are listed before you accept a change, for you to check."),
    "home.how": ("怎样开始", "How to start"),
    "home.how.create": ("登录，建一趟行程", "Sign in and create a trip"),
    "home.how.create.note": (
        "写下去哪里、哪几天，再写几条要求。",
        "Say where, which days, and a few things that matter to you."),
    "home.how.sentence": ("想改，写一句话", "To change it, write one sentence"),
    "home.how.sentence.note": (
        "例如：“周四下午想休息，晚饭要有素食。”先给你看改前改后，点“采用”才存；存了以后也能在版本记录里切回任意一版。",
        "For example: “Keep Thursday afternoon free, and dinner needs vegetarian options.” You see before and after, and nothing "
        "is saved until you choose Accept. You can switch back to any earlier version in the version list afterwards."),
    "home.how.hand": ("在行程页上改", "Change it on its page"),
    "home.how.hand.note": (
        "加一条安排、去掉一条、记一条要求，每次都存成新的一版。",
        "Add or remove a stop, or note a request. Each change is saved as a new version."),
    "home.how.app": ("也可以在 AI 应用里接着聊", "Or carry on in your AI app"),
    "home.how.app.note": (
        "Claude、ChatGPT 这类应用能接上同一趟行程。登录以后，页面上有各家的步骤。",
        "Claude, ChatGPT and similar apps can work on the same trip. The steps for each app are on the site once you sign in."),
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
        '以后不想让它再用，在<a href="/account">账号页</a>点“断开”就行。',
        'To stop an app later, choose “Disconnect” on <a href="/account">your account page</a>.',
    ),
    "connect.closed": (
        "现在只有受邀的账号能把 AI 应用接上来，这个账号还不在里面。在网站上建行程、改行程不受影响。",
        "Only invited accounts can connect an AI app for now, and this account is not one of them. You can still create and change "
        "trips on this site."),
    "connect.claude": ("Claude（网页、桌面版）", "Claude (web and desktop)"),
    "connect.claude.1": ('打开 <a href="https://claude.ai/customize/connectors">连接器页面</a>，点 Add，再点 Add custom connector。',
                         'Open the <a href="https://claude.ai/customize/connectors">connectors page</a>. Choose Add, then Add custom connector.'),
    "connect.claude.2": ("粘贴上面的网址，点 Continue；Sign-in method 选 OAuth，再点 Add。",
                         "Paste the address above and choose Continue. Set Sign-in method to OAuth, then choose Add."),
    "connect.claude.3": ("在打开的页面里登录，点“允许”。没有自动打开的话，点 Connect。",
                         "Sign in on the page that opens and choose “Allow”. If no page opens, choose Connect."),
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
    "login.lede": ("行程只有你自己能看", "Only you can see your trips"),
    "login.lede.alone": ("行程只有你自己能看", "Only you can see your trips"),
    "login.with": ("用 {name} 登录", "Continue with {name}"),
    "login.email": ("用邮箱登录", "Sign in by email"),
    "login.email.address": ("邮箱", "Email address"),
    "login.email.go": ("用邮箱收验证码", "Email me a code"),
    "login.email.wait": ("正在发送……", "Sending…"),
    "login.email.or": (" 或 ", " or "),
    "login.email.others": ("也可以用 {others} 登录。", " You can also sign in with {others}."),
    "login.new": ("第一次登录会自动注册", "New here? This creates your account"),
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
    "login.error.provider_misconfigured": ("我们这边的登录设置有问题，登录暂时走不通。", "Our sign-in setup has a problem, so sign-in does not work right now."),
    "login.error.invalid_id_token": ("对方返回的身份信息没通过核验，请重试。", "The identity that came back could not be verified. Please try again."),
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
    "login.error.email_invalid": ("这个邮箱地址写得不对，请检查一下。", "This is not a complete email address. Please check it."),
    "login.error.email_nowhere": ("找不到 {domain} 这个邮箱域名，请检查有没有写错。", "There is no email domain called {domain}. Please check the spelling."),
    "login.error.email_disposable": (
        "这是一次性邮箱，不能用来登录。请换成你平时用的邮箱。",
        "This is a temporary address, which cannot be used to sign in. Please use the one you normally read."),
    "login.error.email_often": (
        "一小时里已经给这个邮箱发过好几封验证码了。先找最新的那封；没有的话，过 {minutes} 分钟再要。",
        "Several codes were sent to this address within the hour. Look for the newest email first, or ask again in {minutes} minutes."),
    "login.error.email_guesses": (
        "这个邮箱今天填错的次数太多，先不再发验证码了。请明天再来。",
        "Too many wrong codes were entered for this address today, so no more are sent. Please come back tomorrow."),
    "login.error.email_network": (
        "你现在用的网络一小时里要了太多次验证码。请过 {minutes} 分钟再要。",
        "Too many codes were asked for from your network within the hour. Please ask again in {minutes} minutes."),
    "login.error.email_day_full": ("今天的验证码邮件发完了，请明天再来。", "All of today’s sign-in emails have been sent. Please come back tomorrow."),
    "login.error.email_not_sent": (
        "验证码没有发出去，是我们这边的问题。请过几分钟再试。",
        "The email could not be sent. The problem is on our side. Please try again in a few minutes."),
    "login.error.email_code_format": ("验证码是 6 位数字，请对照邮件再填一次。", "The code is 6 digits. Please check it against the email."),
    "login.error.email_code_wrong": (
        "验证码不对，还能再试 {left} 次。收到不止一封的，请填最新那封里的。",
        "That is not the right code. Tries left: {left}. If you asked for more than one, use the newest email."),
    "login.error.email_code_spent": ("填错 {tries} 次，这个验证码作废了。", "After {tries} wrong tries this code no longer works."),
    "login.error.email_code_expired": (
        "这个验证码过期了、用过了，或者不是在这个浏览器里要的。",
        "This code has expired, was already used, or was asked for in another browser."),
    "login.error.email_taken": (
        "这个邮箱已经能登录另一个有行程的账号，所以没有加上，两边都没有变。要看那边的行程：先退出，再用这个邮箱登录。",
        "This address already opens another account that has trips, so it was not added and nothing changed. To see those trips, "
        "sign out and sign in with this address."),
    "login.error.other": ("登录没有完成，请再试一次。", "Sign-in did not finish. Please try again."),
    # A code by email
    "email.code.title": ("填写验证码", "Enter the code we emailed"),
    "email.code.sent": ("验证码发到了 <b>{address}</b>，{minutes} 分钟内有效。", "We sent a 6-digit code to <b>{address}</b>. It works for {minutes} minutes."),
    "email.code.field": ("6 位验证码", "6-digit code"),
    "email.code.go": ("登录", "Sign in"),
    "email.code.add": ("加上这个邮箱", "Add this address"),
    "email.late": ("没收到？", "No email?"),
    "email.late.how": (
        "先看看垃圾邮件。一两分钟还没到，就重新发一封，之前的验证码随即作废。",
        "Check your spam folder first. If nothing has come after a minute or two, send another one. The earlier code then stops working."),
    "email.late.again": ("重新发送", "Send another code"),
    "email.again.title": ("重新发送验证码", "Get a new code"),
    "email.again.how": ("新的验证码会发到 <b>{address}</b>。", "The new code goes to <b>{address}</b>."),
    "email.late.other": ("换一个邮箱", "Use a different address"),
    "email.add.title": ("加上邮箱", "Add your email address"),
    "email.add.how": (
        "我们发一个 6 位验证码到这个邮箱。填对以后，用这个邮箱也能登录现在的账号。",
        "We send a 6-digit code to the address. Once you enter it, the address also signs in to this account."),
    "email.add.back": ("回到账号页", "Back to your account"),
    # The email itself. Plain sentences: they are also the text version.
    "mail.code.subject": ("{code} 是你的 TripWright 登录验证码", "{code} is your TripWright sign-in code"),
    "mail.code.lead": ("你的 TripWright 登录验证码：", "Your TripWright sign-in code:"),
    "mail.code.how": (
        "回到刚才打开 {site} 的浏览器，把它填进去就能登录。{minutes} 分钟内有效，只能用一次。",
        "Go back to the browser where you opened {site} and enter it to sign in. It works once, for {minutes} minutes."),
    "mail.add.subject": ("{code} 是你的 TripWright 验证码", "{code} is your TripWright confirmation code"),
    "mail.add.lead": ("把这个邮箱加进 TripWright 账号的验证码：", "The code to add this address to a TripWright account:"),
    "mail.add.how": (
        "只有那个账号是你自己的，才把它填进刚才打开 {site} 的浏览器。填好以后，用这个邮箱登录会打开那个账号。{minutes} 分钟内有效，只能用一次。",
        "Enter it only if that account is yours: go back to the browser where you opened {site}. After that, signing in with this address "
        "opens that account. It works once, for {minutes} minutes."),
    "mail.care": ("不要把验证码告诉别人。TripWright 不会向你要。", "Do not give the code to anyone. TripWright never asks you for it."),
    "mail.ignore": (
        "不是你要的？可以不管这封邮件。没有验证码，别人用不了你的邮箱登录。",
        "Did not ask for it? You can ignore this email. Without the code, nobody can sign in with your address."),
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
    "error.410": ("分享的人收回了它，或者它过期了。", "The person who shared it withdrew it, or it has expired."),
    "error.title.429": ("操作太快了", "Too many requests"),
    "error.429": ("请过一分钟再试。", "Please wait a minute and try again."),
    "error.title.other": ("这一页暂时打不开", "This page cannot be opened right now"),
    "error.other": ("请稍后再试。", "Please try again later."),
    "error.home": ("回到首页", "Go to the home page"),
    # Trips
    "trips.title": ("主页", "Home"),
    "trips.mine": ("我的行程", "My trips"),
    "trips.empty": ("还没有行程", "No trips yet"),
    "trips.empty.plan": (
        "还没有排好的安排。先用上面的“排行程”面板排一趟，或在下面手动加一条；也可以先用一句话说说想去哪、哪几天。",
        "Nothing is planned yet. Use the “Plan this trip” panel above, or add a stop below; you can also say where and which days in one sentence."),
    "trips.empty.plan.manual": (
        "还没有排好的安排。在下面手动加一条，或先用一句话说说想改什么。",
        "Nothing is planned yet. Add a stop below yourself, or say in one sentence what you want to change."),
    "trips.empty.new": (
        "还没有行程。先在下面填目的地和日期新建一趟，或者看看示例行程。",
        "No trips yet. Create one below with a destination and dates, or look at the example trip."),
    "trips.example.title": ("示例行程", "Example trip"),
    "trips.example.note": ("维也纳三天的虚构示例：真互动地图、按天 / 一张表 / 按路线三种看法。", "A fictional three-day Vienna example with a real interactive map and three views: day by day, one table, and route."),
    "trips.delete": ("删除", "Delete"),
    "trips.deleted.title": ("最近删除的行程", "Recently deleted trips"),
    "trips.deleted.note": ("删掉后行程保留在这里，可以恢复；彻底删除则找不回来。", "Deleted trips stay here so you can restore them; deleting one forever cannot be undone."),
    "trips.deleted.restore": ("恢复", "Restore"),
    "trips.deleted.purge": ("彻底删除", "Delete forever"),
    "trips.deleted.empty": ("没有最近删除的行程。", "No recently deleted trips."),
    "trips.updating": ("更新中", "Updating"),
    "trips.planning": ("正在排行程", "Planning now"),
    "trips.restored": ("已经恢复那趟行程。", "The trip was restored."),
    "trips.purged": ("已经彻底删除那趟行程。", "The trip was deleted for good."),
    "trips.empty.before": (
        "以前用 {others} 登录过？先退出，用那一种登录，再到账号页加上这个邮箱。以前的行程在那个账号里。",
        "Have you signed in with {others} before? Your trips are in that account. Sign out, sign in that way, then add this address "
        "on your account page."),
    "trips.empty.alone": ("还没有行程", "No trips yet"),
    "trips.new": ("新建行程", "New trip"),
    "trips.name": ("行程名称（可以不填，留空自动按目的地起名）", "Trip name (optional; left empty, it is named after the places and days)"),
    "trips.name.eg": ("例如：维也纳三日", "For example: Three days in Vienna"),
    "trips.dates": ("日期", "Dates"),
    "trips.start": ("开始", "Start"),
    "trips.end": ("结束", "End"),
    "trips.areas": ("去哪", "Where to"),
    "trips.areas.eg": ("布拉格、柏林", "Prague, Berlin"),
    "trips.wants": ("要求（可以不填）", "Anything to keep in mind (optional)"),
    "trips.wants.eg": ("每天九点半以后出门；晚饭要有素食", "Never leave before 9:30; dinner needs vegetarian options"),
    "trips.create": ("建行程", "Create trip"),
    "trips.connect": (
        '在 Claude、ChatGPT 里用：<a href="/connect">连接 AI 应用</a>',
        'Use it in Claude or ChatGPT: <a href="/connect">Connect an AI app</a>',
    ),
    # Connected AI apps
    "apps.title": ("AI 应用", "AI apps"),
    "apps.note": (
        "这些应用可以看到并修改你的行程，退出登录以后它们仍然连着。",
        "These apps can see and change your trips. They stay connected after you sign out.",
    ),
    "apps.none": ("还没有接上 AI 应用。", "No AI app is connected yet."),
    "apps.connect": ('<a href="/connect">连接 AI 应用</a>', '<a href="/connect">Connect an AI app</a>'),
    "apps.on_device": ("在电脑上运行的程序", "A program on a computer"),
    "apps.since": ("{day}连上", "Connected {day}"),
    "apps.end": ("断开", "Disconnect"),
    "apps.end.which": ("断开 {app}", "Disconnect {app}"),
    "apps.ended": ("已断开。它现在读不到、也改不了你的行程。", "Disconnected. It can no longer read or change your trips."),
    # Deleting
    "delete.trip.link": ("删除行程", "Delete trip"),
    "delete.trip.title": ("把这趟行程移到最近删除？", "Move this trip to Recently deleted?"),
    "delete.trip.what": (
        "会把它移到主页底部的“最近删除的行程”，在那里可以恢复，也可以彻底删除。移走以后连着的 AI 应用读不到它，别的行程不变。",
        "This moves the trip to Recently deleted on the home page, where you can restore it or delete it forever. While it is there, "
        "connected AI apps cannot read it. Your other trips stay as they are."),
    "delete.trip.soft.note": ("移到最近删除后可恢复；彻底删除才找不回来。", "Once in Recently deleted it can be restored; only Delete forever cannot be undone."),
    "delete.trip.kept": (
        "已经从它带到别的行程里的要求，留在那些行程里。旧备份里还会留着，30 天内清掉。AI 应用已经读走的内容，要在那个应用里删。",
        "Requests already carried from it into another trip stay there. Older backups keep a copy for up to 30 days. What an AI app has "
        "already read must be deleted in that app."),
    "delete.forever": ("删了找不回来。", "This cannot be undone."),
    "delete.trip.no": ("不删，回到行程", "Keep it"),
    "delete.trip.go": ("移到最近删除", "Move to Recently deleted"),
    "delete.trip.changed": (
        "没有删：你打开那一页以后，这个名字换成了另一趟行程。要删的是下面这一趟，就再点一次。",
        "Nothing was deleted: since you opened that page, another trip has taken this name. If you mean the one below, choose again."),
    "delete.trip.done": ("行程已删除，已移到主页的“最近删除的行程”，可以随时恢复。", "The trip was deleted. It is in Recently deleted on the home page and can be restored there."),
    "delete.trip.restore": ("恢复那趟行程", "Restore the trip"),
    "delete.trip.later": (
        "那趟行程谁也打不开了。服务器上可能还有没清掉的内容，会每小时自动再清，直到清完。",
        "Nobody can open that trip any more. Some of it may still be on the server, which tries again every hour until all is gone."),
    "account.title": ("账号", "Your account"),
    "account.who": ("当前登录的是 <b>{name}</b>。", "You are signed in as <b>{name}</b>."),
    "account.ways.email": ("邮箱：{address}", "Email: {address}"),
    "account.ways": ("已绑定的登录方式", "Signed-in methods"),
    "account.allowance": ("免费次数", "Free use"),
    "account.allowance.total": ("免费次数还剩 {left} / {total} 次（建立与修改合计）", "{left} of {total} free uses left (creating and changing combined)"),
    "account.allowance.plans": ("排一趟新行程：还剩 {left} 次（共 {total} 次）", "Plan a new trip: {left} left (out of {total})"),
    "account.allowance.changes": ("用一句话改行程：还剩 {left} 次（共 {total} 次）", "Change a trip in one sentence: {left} left (out of {total})"),
    "account.allowance.unlimited": ("本账号不限次数（本人与测试账号）", "No limit on this account (owner and test accounts)"),
    "account.ways.bound": ("已绑定：{name}", "Signed in with: {name}"),
    "account.ways.none": ("还没有登录方式。", "No way to sign in yet."),
    "account.allowance.note": ("用完以后可以自己动手排，手动改行程不限次数", "When they are used up, you can plan and edit trips yourself, with no limit"),
    "delete.account.link": ("删除账号", "Delete account"),
    "delete.account.title": ("删除账号？", "Delete account?"),
    "delete.account.what": ("这些会一起删掉：", "All of this is deleted:"),
    "delete.account.trips": ("{n} 趟行程", "Trips ({n})"),
    "delete.account.deleted_trips": ("{n} 趟最近删除中的行程", "Recently deleted trips ({n})"),
    "delete.account.ways": ("{n} 种登录方式", "Ways to sign in ({n})"),
    "delete.account.apps": ("{n} 个连着的 AI 应用，马上断开", "Connected AI apps, disconnected at once ({n})"),
    "delete.account.again": ("以后用同样的方式登录，会是一个全新的空账号。", "Signing in the same way later starts a new, empty account."),
    "delete.account.kept": (
        "当天让模型花了多少钱，按打乱后的登录方式再留两天。旧备份里还会留着，30 天内清掉。AI 应用已经读走的内容，要在那个应用里删。",
        "What the model cost today is kept for two more days under a scrambled form of how you signed in. Older backups keep a copy for up to 30 days. What an AI app has already read must be deleted in that app."),
    "delete.account.counted": (
        "用掉的免费次数再留 30 天，存的是打乱后的登录编号，免得删号重来又从头算。",
        " How much of the free use you had is kept for 30 more days, under a scrambled form of your sign-in, so that deleting the account "
        "does not start the count again."),
    "delete.account.words": ("删除账号", "delete my account"),
    "delete.account.type": ("要删，就在这里输入“{words}”", "To delete it, type “{words}” here"),
    "delete.account.no": ("不删，回到账号页", "Keep my account"),
    "delete.account.go": ("永久删掉账号和全部行程", "Delete my account and all trips"),
    "delete.account.words.wrong": ("没有删：输入的字对不上。", "Nothing was deleted: the words do not match."),
    "delete.account.changed.wrong": (
        "没有删：你打开那一页以后，换了登录的账号。要删的是现在这个账号，就重新输入。",
        "Nothing was deleted: you have signed in to a different account since you opened that page. If you mean this one, type the words again."),
    "delete.account.done": ("账号已经删掉", "Your account was deleted"),
    "delete.account.later": (
        "服务器上可能还有没清掉的内容，会每小时自动再清，直到清完。",
        "Some of your data may still be on the server, which tries again every hour until all is gone."),
    "delete.account.done.note": (
        "你的行程、登录方式和 AI 应用的连接都没了。AI 应用已经读走的内容，要在那个应用里删。",
        "Your trips, ways to sign in and connections to AI apps are gone. What an AI app has already read must be deleted in that app."),
    "trips.sign_in": ("再加一种登录方式", "Add another way to sign in"),
    "trips.sign_in.why": ("加上以后，用哪一种登录都能看到同样的行程。", "After that, either way of signing in opens the same trips."),
    "trips.sign_in.add": ("加上 {provider}", "Add {provider}"),
    "trips.sign_in.add.email": ("加上邮箱", "Add an email address"),
    "trips.link.telegram": ("加上 Telegram", "Add Telegram"),
    "trips.link.wechat": ("加上微信小程序", "Add the WeChat mini program"),
    "trips.link.enter": ("用过网站？", "Used the website before?"),
    "trips.link.enter.note": (
        '网站上的行程还没有出现在这个账号里。<a href="/auth/link">把网站账号接上</a>，两边就是同一批行程。',
        'Trips from the website are not in this account yet. <a href="/auth/link">Connect your website account</a> and both have the same trips.'),
    # Joining two accounts: one side shows a code, the other enters it, the first agrees
    "link.enter.title": ("把网站账号接上", "Connect your website account"),
    "link.enter.how": (
        "在浏览器里登录这个网站，点页面上方你的名字进账号页，在“再加一种登录方式”里点这个应用的名字，会看到 8 位连接码。填在这里。",
        "Sign in to this website in a browser and open your account page (your name at the top). Under “Add another way to sign in”, "
        "choose this app. Enter the 8-character code shown there."),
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
    "link.way.email": ("邮箱", "Email"),
    "link.way.telegram": ("Telegram", "Telegram"),
    "link.way.wechat": ("微信", "WeChat"),
    "link.way.dev_local": ("本机试用账号", "Test account on this computer"),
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
    "bot.trips.alone": ("你的行程在这里，点开就能看、能改。这里不聊天。",
                        "Your trips are here. Open them to read and change. This bot does not chat."),
    "bot.trips.open": ("打开我的行程", "Open my trips"),
    "bot.link": ("点下面的按钮，把网站账号接上。", "Use the button below to connect your website account."),
    "bot.link.open": ("接上网站账号", "Connect my account"),
    "trip.days": ("{n} 天", "{n} days"),
    "trip.day": ("1 天", "1 day"),
    "trip.version": ("第 {n} 版", "Version {n}"),
    "trip.plan": ("每天的安排", "Day by day"),
    "trip.map.open": ("地图 ↗", "Maps ↗"),
    "trip.map.several": ("在地图里打开：", "Open in Maps: "),
    "trip.map.search": ("在地图里搜 ↗", "Search in Maps ↗"),
    "trip.map.day.label": ("按天筛选地图", "Filter the map by day"),
    "trip.map.day.all": ("全部", "All"),
    "trip.flight.title": ("查机票比价", "Compare flights"),
    "trip.flight.origin": ("出发地", "From"),
    "trip.flight.origin.ph": ("如 ARN / 北京", "e.g. ARN / London"),
    "trip.flight.dest": ("目的地", "To"),
    "trip.flight.dest.ph": ("城市或三字码", "City or IATA code"),
    "trip.flight.start": ("出发日期", "Depart"),
    "trip.flight.end": ("返程日期", "Return"),
    "trip.flight.google": ("Google Flights ↗", "Google Flights ↗"),
    "trip.flight.skyscanner": ("Skyscanner ↗", "Skyscanner ↗"),
    "trip.flight.note": (
        "免登录打开外部比价页；选好航班后把确认单截图或 PDF 拖进攻略页，即可落成行程时间点。",
        "Opens an external comparison site without signing in. After you pick a flight, drop the confirmation screenshot or PDF into the trip’s guides page to pin it as a timed stop."),
    "trip.empty_day": ("还没有安排。", "Nothing planned yet."),
    "trip.planning.badge": ("正在排行程", "Planning now"),
    "trip.updating.badge": ("更新中（有未采用的改动）", "Updating (an unaccepted change is waiting)"),
    "trip.view.label": ("查看方式", "View"),
    "trip.view.day": ("按天", "By day"),
    "trip.view.table": ("一张表", "One table"),
    "trip.view.route": ("按路线", "Route"),
    "trip.table.date": ("日期", "Date"),
    "trip.table.time": ("时间", "Time"),
    "trip.table.what": ("安排", "What"),
    "trip.table.place": ("地图", "Map"),
    "trip.map.panel": ("路线地图", "Route map"),
    "trip.route.title": ("路线图（可点图钉）", "Route map (pins are clickable)"),
    "trip.route.no_coords": ("有些地点还没有坐标，按先后列在下面。", "Some places have no coordinates; they are listed in order below."),
    "trip.route.selected": ("已选：第 {n} 站", "Selected: stop {n}"),
    "trip.route.selected.many": ("已选：第 {n} 站", "Selected: stops {n}"),
    "trip.wants": ("要求", "Requests"),
    "trip.wants.none": ("还没有要求", "None yet"),
    "trip.carried": ("上一趟说过的，这趟还算数吗？", "You said this on an earlier trip. Does it still hold?"),
    "trip.carried.keep": ("照用", "Yes"),
    "trip.carried.leave": ("这趟不用", "Not this time"),
    "trip.unsaved": (
        "还没有存下的方案。在 AI 应用里接着说，存下第一版以后，这里就能看到。",
        "No plan is saved yet. Continue in your AI app; the first saved version shows here.",
    ),
    "trip.unsaved.alone": (
        "还没有存下的方案。存下第一版以后，这里就能看到。",
        "No plan is saved yet. The first saved version shows here.",
    ),
    "trip.zone.unknown": (
        "没认出这趟去哪里，时间先按 UTC 算。在连好的 AI 应用里说一声目的地和当地时区，就能改过来。",
        "The place of this trip was not recognized, so times are read as UTC for now. Tell your connected AI app where you are going and its time zone to correct this.",
    ),
    "trip.zone.unknown.alone": (
        "没认出这趟去哪里，时间先按 UTC 算。",
        "The place of this trip was not recognized, so times are read as UTC for now."),
    "trip.want.met": ("用在", "used at"),
    "trip.want.link": ("{text} → 第 {n} 站", "{text} → Stop {n}"),
    "trip.want.stop": ("第 {n} 站", "Stop {n}"),
    "trip.want.traded": ("这一版让步了：{reason}", "Given up in this version: {reason}"),
    "trip.checks": ("要确认的", "To confirm"),
    "trip.checks.inline": ("待核：{question}", "To confirm: {question}"),
    "trip.pages": ("专题与工具", "Topics and tools"),
    "trip.app": ("预算计算器与转发外部 AI", "Budget calculator and forward to an external AI"),
    "trip.guides": ("攻略（{n} 页）", "Guides ({n})"),
    "trip.source": ("出处：{source}", "Source: {source}"),
    "trip.source.guides": ("看这张攻略", "See the guide"),
    "trips.plan": ("建好后用网站排一趟行程（免费次数还剩 {left} / {total} 次，建立与修改合计）", "Plan it on the site after creating it ({left} of {total} free uses left, creating and changing combined)"),
    "trips.plan.unlimited": ("建好后用网站排一趟行程（本账号不限次数，本人与测试账号）", "Plan it on the site after creating it (no limit on this account: owner and test accounts)"),
    "trips.name.optional": ("行程名称（可以不填）", "Trip name (optional)"),
    "trips.quick.dates": ("快捷日期", "Quick dates"),
    "trips.quick.3": ("3 天", "3 days"),
    "trips.quick.5": ("5 天", "5 days"),
    "trips.quick.7": ("7 天", "7 days"),
    "trips.travelers": ("同行人数 / 构成", "Travelers"),
    "trips.travelers.note": ("默认 1 人；之后也可以在行程里补填", "One person by default; you can add or change this later in the trip"),
    "trips.travelers.1": ("1 人", "1 person"),
    "trips.travelers.2": ("2 人", "2 people"),
    "trips.travelers.family": ("亲子", "Family"),
    "trips.travelers.friends": ("朋友", "Friends"),
    "trips.pace": ("节奏（可选）", "Pace (optional)"),
    "trips.pace.note": ("可以先不选，之后补填", "Optional; you can add it later"),
    "trips.pace.relaxed": ("轻松", "Relaxed"),
    "trips.pace.medium": ("适中", "Balanced"),
    "trips.pace.packed": ("紧凑", "Packed"),
    "trips.guides.inline": ("同时添加攻略（可选：粘贴文字 / 链接或选文件）", "Add guides at the same time (optional: paste text, a link, or choose a file)"),
    "trips.guides.note": ("建立后会写进这趟行程的攻略库；如果勾选立即排程，会带着这批攻略一起排。", "After creating the trip these go into its guides library; if planning is checked, the plan uses them straight away."),
    "trips.guides.text": ("粘贴攻略文字", "Paste guide text"),
    "trips.guides.link": ("攻略链接", "Guide link"),
    "trips.guides.file": ("选择攻略文件", "Choose a guide file"),
    "trips.guides.file.picked": ("已选择：{name}", "Selected: {name}"),
    "trip.guides.failed": ("这些攻略没有收下：{detail}", "These guides were not added: {detail}"),
    # A change in one sentence: the model proposes, the traveler decides
    "ask.title": ("用一句话改", "Change it in one sentence"),
    "ask.what": ("想怎么改", "What should change"),
    "ask.eg": ("例如：第二天下雨，换成室内的；午饭早一点", "For example: it rains on day two, make it indoors; lunch a bit earlier"),
    "ask.sends": (
        "这句话和行程会发给 {company} 的模型，别写密码、卡号、证件号。<a href=\"/privacy#model\">了解更多</a>",
        "This sentence and this trip are sent to {company}’s model. Keep passwords, card numbers and ID numbers out. <a href=\"/privacy#model\">Learn more</a>"),
    "ask.go": ("查看改动", "Review the change"),
    "ask.wait": ("正在读行程、想怎么改，通常 5 到 20 秒", "Reading the trip and working out the change, usually 5 to 20 seconds"),
    "ask.note": ("还没保存", "Not saved yet"),
    "ask.answer": ("回答它，或者换个说法", "Answer, or put it another way"),
    "ask.said": ("你说：{sentence}", "You said: {sentence}"),
    "ask.draft": ("改成这样？还没有存", "Like this? Not saved yet"),
    "ask.question": ("先问你一句", "One question first"),
    "ask.no_change": ("这句没有改动行程", "This did not change the trip"),
    "ask.refused": ("这样改存不进去，行程没有变", "This cannot be saved; the trip is unchanged"),
    "ask.added": ("新加", "Added"),
    "ask.removed": ("去掉", "Removed"),
    "ask.changed": ("改动", "Changed"),
    "ask.day_title": ("这一天的标题", "Title of the day"),
    "ask.breaks": ("你说过必须守：{text}。采用就是这次破例。依据是你这句话里的“{quote}”。", "You said this must hold: {text}. Accepting makes an exception this time, because your sentence says “{quote}”."),
    "ask.must": ("你说过必须守的，采用前对一眼", "What you said must hold: look at these before you accept"),
    "ask.must.checked": ("程序核过，守住了", "Checked by the service: met"),
    "ask.must.kept": ("模型说守住了，没有核", "The model says it is met; not checked"),
    "ask.must.not_mentioned": ("模型没提到，请你看", "The model did not mention it; please look"),
    "ask.private.kept": ("这段没给模型看，原样留着：{text}", "Not shown to the model, kept as it is: {text}"),
    "ask.private.lost": ("这段没给模型看，会跟着去掉：{text}", "Not shown to the model, and removed with it: {text}"),
    "ask.requests": ("碰到你提过的这几条", "What you asked for before, and this change"),
    "ask.kept": ("守住了", "Met"),
    "ask.given_up": ("这次让步", "Given up here"),
    "ask.exception": ("这次例外", "An exception this time"),
    "ask.remember": ("还会记下这几条要求", "These requests would be recorded too"),
    "ask.unchecked": ("还没核实，去之前自己查一下", "Not verified; check before you rely on it"),
    "ask.adopt": ("采用改动", "Accept change"),
    "ask.adopt.exception": ("破例并采用", "Accept with the exception"),
    "ask.discard": ("不要", "Discard"),
    "ask.close": ("知道了", "Close"),
    "ask.saved": ("已经采用刚才的改动，现在是第 {n} 版。", "The change is saved. This is version {n}."),

    "ask.versions.title": ("版本记录（可切到任意一版）", "Version history (switch to any version)"),
    "ask.versions.current": ("当前版本", "Current"),
    "ask.versions.switch": ("切到这一版", "Switch to this version"),
    "ask.versions.restored": ("恢复到第 {n} 版", "Restored from version {n}"),
    "ask.versions.first": ("第一版", "First version"),
    "ask.versions.empty": ("还没有版本。", "No versions yet."),
    "ask.why.time_taken": ("有两条安排在时间上重叠。", "Two stops would overlap."),
    "ask.why.too_tight": ("赶不上那天定好的时间：{about}。", "It would not leave enough time for what is fixed that day: {about}."),
    "ask.why.booked": ("这一条已经订好或时间定死了：{about}。先改预订，再改行程。", "This is booked or has a fixed time: {about}. Change the booking first, then the trip."),
    "ask.why.must": ("你说过必须守：{about}。要破例，就在这句话里写明这次例外。", "You said this must hold: {about}. To make an exception, say so in the sentence."),
    "ask.why.decided": ("它会改掉你在 AI 应用里定下的一件事。在那里说一声再改。", "It would change something you settled in your AI app. Say so there to change it."),
    "ask.why.no_such_day": ("{about} 不在这趟行程里。", "{about} is not a day of this trip."),
    "ask.why.private": ("新写的文字里有存不了的内容，例如密码、卡号、证件号，或者会盖掉一段不给模型看的文字。", "The new text holds something a trip does not take, such as a password, a card or an ID number, or it would replace text the model is not shown."),
    "ask.why.other": ("和行程里已经定下的内容对不上。换个说法再试。", "It does not fit what is settled in the trip. Try putting it another way."),
    "ask.connect": ('可以接着用<a href="/connect">连好的 AI 应用</a>改，不受这个额度限制。', 'You can go on in <a href="/connect">a connected AI app</a>, which this limit does not cover.'),
    "ask.left": ("免费次数还剩 {n} / {total} 次（建立与修改合计）。", "{n} of {total} free uses left (creating and changing combined)."),
    "ask.left.unlimited": ("本账号不限次数（本人与测试账号）。", "No limit on this account (owner and test accounts)."),
    "ask.left.none": ("5 次免费额度已用完（建立与修改合计），手动改行程不限次数。", "All 5 free uses (creating and changing combined) have been used; editing the trip yourself has no limit."),
    # Uploaded guides: why a file or a page was not taken or not read. The page of the guides shows them by their code.
    "guide.error.upload_unfinished": ("还没传完。再选一次同一个文件，会从断的地方接着传。",
                                      "Not fully uploaded yet. Choose the same file again and it goes on where it stopped."),
    "guide.error.empty": ("里面没有内容。", "There is nothing in it."),
    "guide.error.file_too_large": ("文件太大。分成几份再传。", "The file is too large. Split it into parts."),
    "guide.error.trip_full": ("这趟行程的攻略满了，后面的没有收。删掉用不上的再传。",
                              "This trip has all the guide pages it can hold; the rest was not taken. Delete some you do not need and send it again."),
    "guide.error.account_full": ("你的攻略占满了空间，这一份没有收。删掉不用的文件再传。",
                                 "Your guides take up all your space, so this was not taken. Delete files you do not need and try again."),
    "guide.error.site_full": ("网站的存储这会儿满了，没有收。请过一天再试。", "The site has no storage left right now, so this was not taken. Please try again in a day."),
    "guide.error.unsupported": ("这种文件读不了。可以传图片、PDF、Word（docx）、文字文件或 zip 压缩包。",
                                "This kind of file cannot be read. You can send pictures, PDF, Word (docx), text files or a zip archive."),
    "guide.error.encrypted": ("文件有密码，打不开。去掉密码再传，或者截图。", "The file has a password and cannot be opened. Remove the password, or take screenshots."),
    "guide.error.unreadable": ("文件坏了，读不出来。换一份再传，或者截图。", "The file is damaged and cannot be read. Send another copy, or take a screenshot."),
    "guide.error.unpacks_too_large": ("压缩包解开后太大，后面的没有读。分成几个包再传。",
                                      "The archive unpacks to too much; the rest was not read. Split it into smaller ones."),
    "guide.error.image_too_large": ("这张图的尺寸太大（超过 5000 万像素）。裁成几张再传。", "This picture is too large (over 50 million pixels). Cut it into parts and send those."),
    "guide.error.text_too_long": ("文字太长。分成几份再存。", "The text is too long. Split it into parts."),
    "guide.error.expired": ("一天之内没有读完，原文件已经删了。请再传一次。", "It could not be read within a day, and the original was deleted. Please send it again."),
    "guide.error.picture_gone": ("原图已经删了，没法重读。请再传一次这一张。", "The original is deleted, so it cannot be read again. Please send this one again."),
    "guide.error.budget_spent": ("今天读图的额度用完了，明天（UTC 零点以后）自动接着读，不用重传。",
                                 "Today's allowance for reading pictures is used up. It goes on by itself tomorrow (after midnight UTC); nothing has to be sent again."),
    "guide.error.your_day_spent": ("你今天在这里能用的份额用完了，这一页今天不再读，也不用重传；明天（UTC 零点以后）自动接着读。",
                                   "You have used your share for today, so this page is not read until tomorrow (after midnight UTC); nothing has to be sent again."),
    "guide.error.model_unavailable": ("试了几次都没读成。点“重试”再读一次。", "Several attempts to read it failed. Choose “Try again”."),
    "guide.error.not_readable_for_model": ("模型没能读出这一页。可以重试，或者自己把要紧的字写进来。",
                                           "The model could not read this page. Try again, or type in what matters yourself."),
    "guide.error.blurred": ("这张太模糊，字只能靠猜，所以没有抄。换一张清楚的再传。", "This picture is too blurred: the words could only be guessed, so they were not copied. Please send a sharper one."),
    "guide.error.not_failed": ("这一页已经读好了，或者正在读。", "This page has been read already, or is being read."),
    "guide.error.link_invalid": ("这不是能打开的网址。", "This is not an address that can be opened."),
    "guide.error.link_needs_sign_in": ("这个网站要登录才看得到，我们打不开。请把内容截图传上来。",
                                       "This site shows it only to people who are signed in, so we cannot open it. Please send screenshots of it."),
    "guide.error.link_unreachable": ("这个网址打不开。检查一下，或者把内容截图传上来。", "This address cannot be opened. Check it, or send screenshots of the page."),
    "guide.error.privacy_blocked": ("里面像是有密码、卡号或证件号，没有保存。去掉再存。",
                                    "It seems to hold a password, a card number or an ID number, so it was not saved. Remove it and save again."),
    "guide.error.not_found": ("找不到了，可能已经删掉。", "It is no longer here; it may have been deleted."),
    # Planning a whole trip on the page.
    "plan.title": ("网站排行程", "Plan this trip on the site"),
    "plan.left": ("免费排行程还剩 {plans} 次，免费修改还剩 {changes} 次。", "Free plans left: {plans}. Free changes left: {changes}."),
    "plan.bar.idle": ("还没排过这趟 · 免费次数还剩 {left} / {total} 次（建立与修改合计）", "Not planned yet · {left} of {total} free uses left (creating and changing combined)"),
    "plan.bar.idle.unlimited": ("还没排过这趟 · 本账号不限次数（本人与测试账号）", "Not planned yet · No limit on this account (owner and test accounts)"),
    "plan.bar.idle.none": ("还没排过这趟 · 5 次免费额度已用完（建立与修改合计），手动改行程不限次数", "Not planned yet · All 5 free uses (creating and changing combined) have been used; editing the trip yourself has no limit"),
    "plan.bar.done": ("已由网站排好 · 免费次数还剩 {left} / {total} 次（建立与修改合计）", "Planned on the site · {left} of {total} free uses left (creating and changing combined)"),
    "plan.bar.done.unlimited": ("已由网站排好 · 本账号不限次数（本人与测试账号）", "Planned on the site · No limit on this account (owner and test accounts)"),
    "plan.bar.done.none": ("已由网站排好 · 5 次免费额度已用完（建立与修改合计），手动改行程不限次数", "Planned on the site · All 5 free uses (creating and changing combined) have been used; editing the trip yourself has no limit"),
    "plan.steps.requests": ("整理要求", "Organize requests"),
    "plan.steps.places": ("查地点", "Look up places"),
    "plan.steps.draft": ("排每天草稿", "Draft each day"),
    "plan.steps.check": ("核对与修改", "Check and adjust"),
    "plan.left.unlimited": ("本账号不限次数（本人与测试账号）。", "No limit on this account (owner and test accounts)."),
    "plan.steps.title": ("排程进度（4 步）", "Planning progress (4 steps)"),
    "plan.elapsed": ("已耗时 {seconds} 秒", "Elapsed: {seconds}s"),
    "plan.elapsed.one": ("已耗时 {seconds} 秒", "Elapsed: {seconds}s"),
    "plan.loading.note": ("排完后自动刷新显示；可以随时停止，行程不会改动。", "The page reloads when the plan is ready; you can stop any time without changing the trip."),
    "plan.out": (
        '5 次免费额度已用完（建立与修改合计）。这趟行程和所有安排都还在，下面手动增删改不限次数；也可以接到自己的 <a href="/connect">Claude 或 ChatGPT</a> 里接着排。',
        'All 5 free uses (creating and changing combined) have been used. The trip and everything planned are still here, and you can edit it yourself as often as you like. You can also go on in your own <a href="/connect">Claude or ChatGPT</a>.'),
    "plan.out.alone": (
        "5 次免费额度已用完（建立与修改合计）。这趟行程和所有安排都还在，下面手动增删改不限次数。",
        "All 5 free uses (creating and changing combined) have been used. The trip and everything planned are still here, and you can edit it yourself as often as you like."),
    "plan.start": ("排一趟行程", "Plan the trip"),
    "plan.restart": ("重新排一趟", "Plan it again"),
    "plan.stop": ("停止", "Stop"),
    "plan.state.idle": ("网站还没排过这趟。", "The site has not planned this trip yet."),
    "plan.state.waiting": ("等攻略先读完，马上开始。", "Waiting for the guides to be read, then it starts."),
    "plan.state.working": ("正在排这趟行程…", "Planning this trip…"),
    "plan.state.done": ("这趟排好了。", "The plan is ready."),
    "plan.state.failed": ("这次没有排成。", "This plan did not finish."),
    "plan.state.stopped": ("已经停下，没有改动行程。", "Stopped. The trip is unchanged."),
    "plan.step.requests": ("正在整理你的要求…", "Putting your requests in order…"),
    "plan.step.needs": ("正在整理你的要求…", "Putting your requests in order…"),
    "plan.step.places": ("正在查地点位置…", "Looking up where the places are…"),
    "plan.step.draft": ("正在排出每天的安排…", "Drafting each day…"),
    "plan.step.check": ("正在检查行程和攻略…", "Checking the plan against your trip and guides…"),
    "plan.step.fix": ("正在修改没对上的地方…", "Fixing what did not fit…"),
    "plan.step.save": ("正在保存行程…", "Saving the plan…"),
    "plan.step.other": ("正在排…", "Working on the plan…"),
    "plan.poll.error": ("没连上网站，稍后会再试。", "Could not reach the site; trying again shortly."),
    # Uploaded guides on their own page.
    "guides.title": ("攻略", "Guides"),
    "guides.back": ("← 回到这趟行程", "← Back to this trip"),
    "guides.plan": ("去排行程", "Plan this trip"),
    "guides.upload.title": ("传攻略文件", "Upload guide files"),
    "guides.upload.types": (
        "图片（jpg、png、webp、heic）、PDF、Word（docx）、文字文件（txt、md）或 zip 压缩包，一个文件最大 500 MB，可以一次选多个。",
        "Pictures (jpg, png, webp, heic), PDF, Word (docx), text files (txt, md) or zip archives. Up to 500 MB each; you can choose several at once."),
    "guides.upload.drop": ("或把文件拖到这里", "or drop files here"),
    "guides.upload.choose": ("选择截图或文件", "Choose screenshots or files"),
    "guides.upload.queued": ("等着传…", "Waiting to upload…"),
    "guides.upload.sending": ("正在传：{percent}%", "Uploading: {percent}%"),
    "guides.upload.resume": ("从断的地方接着传…", "Resuming from where it stopped…"),
    "guides.upload.done": ("传完了，正在读。", "Uploaded; reading it now."),
    "guides.upload.failedLabel": ("没传成", "Upload failed"),
    "guides.upload.failed": ("没传成：{detail}", "Upload failed: {detail}"),
    "guides.upload.retry": ("重试", "Try again"),
    "guides.upload.empty": ("选的文件是空的，不能传。", "That file is empty and cannot be uploaded."),
    "guides.upload.unknown": ("没连上网站，请再试一次。", "Could not reach the site. Please try again."),
    "guides.link.title": ("加一个链接", "Add a link"),
    "guides.link.label": ("网页地址", "Web address"),
    "guides.link.go": ("加入", "Add"),
    "guides.link.note": ("只收公开能打开的网页，需要登录的请截图。", "Only pages anyone can open; take screenshots of pages that need a sign-in."),
    "guides.text.title": ("粘贴文字", "Paste text"),
    "guides.text.label": ("把攻略文字贴在这里", "Paste the guide text here"),
    "guides.text.go": ("保存文字", "Save text"),
    "guides.phone.title": ("怎样一次传多张截图或压缩包（iPhone / 安卓分步说明）", "How to upload screenshots or a ZIP from iPhone or Android"),
    "guides.phone.unchecked": ("以上手机步骤尚未在苹果、安卓真机核过。", "These phone steps have not yet been checked on a real iPhone or Android phone."),
    "guides.phone.iphone": (
        "iPhone：在照片里长按一张截图，点“拷贝”，或点“选择”多选几张后点“分享”→“存储到文件”；在 Safari 打开这页，点上面的“选择文件”，选照片或 zip 包。一次选多张时，在“文件”里点右上角“选择”再逐张点选。",
        "iPhone: in Photos, touch and hold one screenshot and choose “Copy”, or choose “Select” to pick several and then “Share” → “Save to Files”. Open this page in Safari and choose “Choose files” above to pick photos or a zip archive. To pick several at once, use “Select” in Files and tap each one."),
    "guides.phone.android": (
        "安卓：在相册或“文件”里长按一张截图进入多选，选好后点“分享”→“保存到文件”，或直接打包成 zip；在 Chrome 打开这页，点“选择文件”一次选多张，或一张张选。",
        "Android: in Gallery or Files, touch and hold one screenshot to select several, then choose “Share” → “Save to Files”, or zip them. Open this page in Chrome and choose “Choose files” to pick several at once, or add them one by one."),
    "guides.phone.onebyone": (
        "没有 zip 也能一张一张传：每次选一张，传完再选下一张。大文件可以断开后重选同一份继续传。",
        "You can also add them one by one: choose one, wait for it to finish, then choose the next. A large file resumes if you choose the same file again after a break."),
    "guides.limits": ("攻略页：已用 {used}／上限 {total} 页 · 单文件最大 {mb} MB", "Guide pages: {used} used of {total} · up to {mb} MB per file"),
    "guides.files.title": ("已传的文件", "Uploaded files"),
    "guides.files.none": ("还没有传过文件。", "No files uploaded yet."),
    "guides.files.pages": ("{done}/{total} 页读好", "{done}/{total} pages read"),
    "guides.files.delete": ("删除文件", "Delete file"),
    "guides.search.label": ("搜攻略", "Search guides"),
    "guides.search.eg": ("搜攻略，例：抱石、咖啡", "Search guides, e.g. climbing, coffee"),
    "guides.search.none": ("没有符合的攻略页。清除搜索看全部。", "No guide pages match. Clear the search to see them all."),
    "guides.search.clear": ("清除搜索", "Clear search"),
    "guides.pages.title": ("已读出的攻略", "Read guides"),
    "guides.pages.none": ("还没有识别出的页面。", "No pages yet."),
    "guides.pages.page": ("第 {n} 页", "Page {n}"),
    "guides.pages.body": ("这一页的文字", "Text of this page"),
    "guides.pages.edit": ("修改", "Edit"),
    "guides.pages.save": ("保存", "Save"),
    "guides.pages.delete": ("删除这一页", "Delete this page"),
    "guides.pages.retry": ("重试", "Try again"),
    "guides.pages.textempty": ("还没有抄下文字。", "No text copied yet."),
    "guides.pages.edited": ("你改过", "Edited by you"),
    "guides.pages.finds": ("识别出的内容", "Found on this page"),
    "guides.pages.nofinds": ("没有认出具体地点或提醒。", "No places or tips found."),
    "guides.pages.used_at": ("用在了", "Used at"),
    "guides.pages.not_used": ("还没用在行程里", "Not used in the trip yet"),
    "guides.pages.image": ("页面缩略图", "Page thumbnail"),
    "guides.state.waiting": ("等待读取", "Waiting"),
    "guides.state.reading": ("正在读", "Reading"),
    "guides.state.done": ("已读好", "Read"),
    "guides.state.failed": ("没读成", "Failed"),
    "guides.kind.sight": ("地点", "Place"),
    "guides.kind.food": ("吃", "Food"),
    "guides.kind.shop": ("店", "Shop"),
    "guides.kind.stay": ("住", "Stay"),
    "guides.kind.transport": ("交通", "Transport"),
    "guides.kind.tip": ("提醒", "Tip"),
    "guides.kind.other": ("其他", "Other"),
    "guides.delete.failed": ("没删成：{detail}", "Could not delete: {detail}"),
    "guides.retry.failed": ("没重试成：{detail}", "Could not try again: {detail}"),
    "guides.poll.error": ("没连上网站，稍后再试。", "Could not reach the site; trying again shortly."),
    # Planning a whole trip, by the code in ``error``. The second form is for someone who cannot connect an AI app.
    "plan.error.no_plans_left": (
        "5 次免费额度已用完（建立与修改合计）。行程都还在，可以自己动手添加和编辑；也可以接到自己的 Claude 或 ChatGPT 里接着排。",
        "All 5 free uses (creating and changing combined) have been used. Your trips are all here, and you can edit them yourself as often as you like. You can also go on in your "
        "own Claude or ChatGPT."),
    "plan.error.no_plans_left.alone": (
        "5 次免费额度已用完（建立与修改合计）。行程都还在，可以自己动手添加和编辑。",
        "All 5 free uses (creating and changing combined) have been used. Your trips are all here, and you can edit them yourself as often as you like."),
    "plan.error.already_planning": ("你的另一趟行程正在排。等它排完或停下，再排这一趟。", "Another of your trips is being planned. Wait until it is done, or stop it, then plan this one."),
    "plan.error.browser_full": (
        "这个浏览器最近 30 天里已经免费排了 {n} 趟，这次没有排。行程还在，可以自己动手改。",
        "The site has planned {n} trips from this browser for free within 30 days, so this one was not planned. The trip is here, and you can edit it yourself."),
    "plan.error.network_full": (
        "你现在用的网络一天里已经免费排了 {n} 趟，这次没有排。请明天再试。行程还在，可以自己动手改。",
        "The site has planned {n} trips from your network for free within a day, so this one was not planned. Please try again tomorrow. The trip is "
        "here, and you can edit it yourself."),
    "plan.error.empty_plan": ("这趟行程还没有日期，没法排。", "This trip has no days yet, so it cannot be planned."),
    "plan.error.budget_spent": (
        "网站今天能花的钱用完了，没有排完，也没有算你一次。明天（UTC 零点以后）再试。",
        "The site has spent its money for today, so the plan was not finished. It does not count as your free one. Try again after midnight UTC."),
    "plan.error.your_day_spent": (
        "你今天在这里能用的份额用完了，没有排完，也没有算你一次。明天（UTC 零点以后）再试。",
        "You have used your share for today, so the plan was not finished. It does not count as your free one. Try again after midnight UTC."),
    "plan.error.too_large": (
        "这趟太大，在一趟的上限里没排完，也没有算你一次。删掉用不上的攻略，或分成两趟再试。",
        "This trip is too large to finish within the limit for one plan. It does not count as your free one. Remove guides you do not need, or split the trip in two."),
    "plan.error.took_too_long": ("排了 5 分钟还没排完，先停下了，没有算你一次。请再试一次。", "The plan was not finished after 5 minutes, so it was stopped. It does not count as your free one. Please try again."),
    "plan.error.model_unavailable": ("模型这会儿没有给出能用的回答，没有排成，也没有算你一次。请稍后再试。", "The model did not give a usable answer just now, so there is no plan. It does not count as your free one. Please try again later."),
    "plan.error.refused": (
        "试了几次，排出来的都和行程里定下的内容对不上，所以没有存，也没有算你一次。看看要求里有没有互相矛盾的。",
        "Each plan broke something settled in the trip, so none was saved. It does not count as your free one. Check whether some of your requests contradict each other."),
    "plan.error.expired": ("网站停过一阵，这次没有排完，没有算你一次。请再试一次。", "The site was interrupted and this plan was not finished. It does not count as your free one. Please try again."),
    "plan.error.guides_failed": (
        "提交的攻略未能读出有效内容，本次未自动排程、未扣免费次数；请重新上传有效攻略或手动点排一趟行程。",
        "The guides you sent could not be read, so this trip was not planned automatically and no free use was taken. Send a readable guide, or start a plan yourself."),
    "plan.error.other": ("没有排成，是我们这边出了错，没有算你一次。请再试一次。", "There is no plan. Something went wrong on our side, and it does not count as your free one. Please try again."),
    "change.error.no_changes_left": (
        "5 次免费额度已用完（建立与修改合计），行程没有变。行程都还在，“自己动手改”不限次数。",
        "All 5 free uses (creating and changing combined) have been used; the trip is unchanged. Your trips are all here, and “Edit it yourself” has no limit."),
    "change.error.invalid_sentence": ("请写一句话，最多 600 字。", "Please write a sentence of at most 600 characters."),
    "change.error.budget_spent": ("今天的免费额度用完了，行程没有变。明天（UTC 零点以后）再来。", "Today’s free allowance is used up; the trip is unchanged. It starts again at midnight UTC."),
    "change.error.your_day_spent": ("你今天在这里能用的份额用完了，行程没有变。明天（UTC 零点以后）再试。", "You have used your share for today, so the trip is unchanged. Try again after midnight UTC."),
    "change.error.ask_limit": ("你今天在这里能用的次数用完了，行程没有变。明天（UTC 零点以后）再来。", "You have used today’s number of sentences here; the trip is unchanged. It starts again at midnight UTC."),
    "change.error.too_fast": ("太快了，请过一分钟再试。行程没有变。", "Too fast. Please try again in a minute. The trip is unchanged."),
    "change.error.model_unavailable": ("模型这会儿没有给出能用的回答，行程没有变。请稍后再试。", "The model did not give a usable answer just now; the trip is unchanged. Please try again later."),
    "change.error.kept_from_model": (
        "没有发出去，行程没有变：这句话里像是有密码、门禁码、订单号、卡号或证件号，而这里的句子会发给 {company} 的模型。去掉那一段再说一遍；要是认错了，换个说法。"
        "门禁码和订单号可以用“自己动手改”记进行程，以后在这里提问时，程序会尽量不发它们，但可能漏掉。密码、卡号和证件号请不要写进行程。",
        "Not sent; the trip is unchanged. This sentence looks like it holds a password, a door code, or a booking, card or ID number, and sentences "
        "here go to {company}’s model. Remove that part and try again, or reword it if this is a mistake. You can add door codes and booking "
        "numbers under “Edit it yourself”; when you ask here later, the site tries to leave them out but can miss some. Please keep passwords, "
        "card numbers and ID numbers out of the trip."),
    "change.error.too_long": ("这趟行程太长，这里的模型读不下。行程没有变。", "This trip is too long for the model here. The trip is unchanged."),
    "change.error.trip_moved": ("行程在这之后又改过，所以没有存。看一眼现在的样子，再说一遍。", "The trip was changed after this, so nothing was saved. Look at it as it is now and say it again."),
    "change.error.draft_gone": ("这份改动已经不在了，行程没有变。请再说一遍。", "This change is no longer here; the trip is unchanged. Please say it again."),
    "change.error.nothing_to_adopt": ("这个回答里没有可以采用的改动。", "There is no change to accept in this answer."),
    "change.error.empty_plan": ("这趟行程还没有存下的方案，没法改。", "This trip has no saved plan to change yet."),
    "trip.change": ("改一改", "Make a change"),
    "trip.change.self": ("自己动手改（加安排／记要求／删安排）", "Edit it yourself (add a stop / record a request / remove a stop)"),
    "trip.add": ("加一条安排", "Add to a day"),
    "trip.add.day": ("哪一天", "Day"),
    "trip.add.time": ("几点", "Time"),
    "trip.add.what": ("做什么，写一句话", "What, in one sentence"),
    "trip.add.eg": ("例如：去听一场音乐会", "For example: go to a concert"),
    "trip.add.place": ("地点（选填，用于地图打开）", "Place (optional, for Maps)"),
    "trip.add.place.eg": ("例如：维也纳艺术史博物馆", "e.g. Kunsthistorisches Museum"),
    "trip.add.go": ("加上", "Add"),
    "trip.want": ("记一条要求", "Record a request"),
    "trip.want.what": ("想要什么，或不想要什么", "What you want, or do not want"),
    "trip.want.eg": ("例如：晚饭要有素食", "For example: dinner needs vegetarian options"),
    "trip.want.go": ("记下", "Record"),
    "trip.drop": ("去掉一条安排", "Remove from the plan"),
    "trip.drop.what": ("哪一条", "Which one"),
    "trip.drop.go": ("去掉", "Remove"),
    "trip.more": (
        '要接着聊、存攻略或核营业时间，在<a href="/connect">连好的 AI 应用</a>里说一句就行。',
        'To talk it through, save guides or check opening hours, just say so in <a href="/connect">a connected AI app</a>.',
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
    "form.error.trip_in_trash": ("没有存：这个行程 ID 还在“最近删除的行程”里，请先恢复或彻底删除它。", "Not saved: this trip ID is in Recently deleted; restore it or delete it forever first."),
    "form.error.invalid_instruction": ("请写一句话，最多 1000 字。", "Please write a sentence of at most 1,000 characters."),
    "form.error.invalid_time": ("请写几点，例如 14:30。", "Please enter a time, for example 14:30."),
    "form.error.other": ("没有存下来，行程还是原样。请改一下再提交。", "Not saved; the trip is unchanged. Please adjust it and submit again."),
    # Example and private overview
    "example.note": (
        "这是一趟虚构的行程：人物、餐馆、场馆和活动都是编的，带地图链接的是真地方。登录以后，你的行程就长这样。",
        "This trip is fictional: the people, restaurants, venues and events are made up; the stops with a map link are real places. After you sign in, your own trips look like this.",
    ),
    "example.badge": ("示例", "Example"),
    "example.note.short": (
        "人物与活动为示例，带地图链接的是真实地点",
        "People and activities are examples; places with a map link are real."),
    "overview.lock": ("重新锁上", "Lock again"),
    "overview.note": ("只有知道口令的人能看。", "Only people with the passcode can see this."),
    "overview.open": ("打开互动视图", "Open the interactive view"),
}

_WEEKDAYS = {"zh": "周一 周二 周三 周四 周五 周六 周日".split(), "en": "Mon Tue Wed Thu Fri Sat Sun".split()}
_MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()


# Whose model it is, by the name of the vendor in ``model_router``.
COMPANIES = {"anthropic": "Anthropic", "vertex": "Google"}


def speaker(lang: str, *, apps: bool = True) -> Say:
    """``apps`` is False for someone who cannot connect an AI app: a text that sends people to one has a second form,
    ``.alone``, which does without."""
    column = LANGUAGES.index(lang)

    def say(key: str, **values: object) -> str:
        sentence = (TEXT[key] if apps else TEXT.get(f"{key}.alone", TEXT[key]))[column]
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


def guide_error(lang: str, code: str) -> str:
    """What happened to an uploaded guide, or to one page of it, and what to do now."""
    return TEXT.get(f"guide.error.{code}", ("", ""))[LANGUAGES.index(lang)]


def plan_error(lang: str, code: str, facts: Mapping[str, object], *, apps: bool = False) -> str:
    """Why a trip was not planned, as plain text; empty for a code that is not about planning."""
    return speaker(lang, apps=apps)(f"plan.error.{code}", **facts) if f"plan.error.{code}" in TEXT else ""


def refusal(code: str, facts: dict, lang: str) -> str:
    """Why a form was not saved, as plain text; a page escapes it."""
    key, facts = f"form.error.{code}", dict(facts)
    if code == "time_taken" and facts:
        free = facts.pop("free")
        key += ".by" if free else ".full"
        facts["free"] = ("、" if lang == "zh" else " or ").join(free)
    return TEXT.get(key, TEXT["form.error.other"])[0 if lang == "zh" else 1].format(**facts)
