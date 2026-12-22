<h1 align="center"><picture><source media="(prefers-color-scheme: dark)" srcset="docs/assets/logo-dark.svg"><img src="docs/assets/logo.svg" alt="tripwright" width="251" height="64"></picture></h1>

<p align="center">TripWright 是给 AI 助手用的开源旅行规划服务：跨对话记住行程，核查交通事实并附来源，生成可分享的网页。</p>

<p align="center"><a href="README.md">English</a> | <strong>简体中文</strong> | <a href="https://zlxdengtianhei.github.io/tripwright/">项目主页</a></p>

<p align="center"><img src="docs/assets/hero.zh-CN.png" alt="tripwright 生成的一趟真实 8 天行程页，三屏手机画面：路线与逐天列表；某一天的关键时刻和要去的地方；同一天的交通与地图" width="100%"></p>
<p align="center"><sub>一趟真实的 8 天行程（布达佩斯、维也纳、萨尔茨卡默古特，2026 年 10 月）和 TripWright 生成的中文页面。人名已换成代号，住处只写到城区。</sub></p>

可以[直接用网站](#直接用网站)，可以[自己部署一份](#自己部署一份)，也可以[先看一趟示例行程](#看示例)。它也会跨对话记住你的偏好，记下每一次改动。它通过 MCP（模型上下文协议，让 AI App 调用外部工具的开放标准）接进 Claude、ChatGPT、Claude Code、Codex 等支持 MCP 的客户端。网站在 [trip.guiming.net](https://trip.guiming.net)：用 GitHub 或 Google 登录，每个人只看得到自己的行程。它刚上线，规模很小；想把行程放在自己的服务器和自己的 Git 仓里，就自己部署一份。

## 能给到什么

- **截图攒成你自己的资料库。** 小红书或别处搜到的攻略，截图一次全发过来。助手转写成文字，把里面的地方存进行程、把要点记进记录，以后的建议都从这里出。也可以让它去调研，查到的连同出处记下来；问到没存的事实，它会去查，查到后也记下。截图本身不存，存的是转写的文字，并标明“截图转写”。
- **一趟行程，多个对话共用。** 你的偏好、同行人、决定和想去的地方只存一份。每收到一条新消息，就带出其中适用的部分；接在同一个服务上的任何 App 都能用。
- **路上的快问：先答，再核。** 遇到快问，助手先按存的计划回答，并标出还没核的地方；核完再说哪里变了。
- **交通事实写明范围。** 每一程给出车次、换乘、查询的时间窗和数据覆盖到哪里为止。没查到只说“没查到”，不说“没有车”。
- **每次改动都有记录。** 每次接受的改动都记下改了什么、谁改的、为什么。在旧版本上算出的结果，不能覆盖新计划。行程存在你自己的 Git 仓里。
- **给朋友看的行程页。** 每次计划有改动，服务就生成逐天的网页，先扫一遍私密信息，再发到你指定的公开仓。这一步可以不做。

回答仍由你的助手所用的模型来写。服务本身（Docker 容器）不调模型、不做决策：多个 agent 与各角色都由你连上的 App（Claude Code、Claude Cowork、ChatGPT 的 work 模式）来跑。TripWright 提供记忆、带来源的事实和改动记录。

## 它怎样工作

```mermaid
flowchart LR
    U(["你"]) -->|"每条消息"| M["主 agent<br/>先调 turn，写回答，<br/>提出并提交计划的改动"]
    M <-->|"7 个 MCP 工具"| S["tripwright 服务<br/>每次 turn 返回眼下适用的内容<br/>和 flow.dispatch：下一步派谁"]
    M -->|"有事实要核"| Q["查证员<br/>交通、天气、营业时间，<br/>每条带出处"]
    M -->|"草稿改了计划"| V["核对员<br/>拿你提过的全部要求<br/>核这份草稿"]
    S <-->|"主副本（可选）"| G[("你的私有<br/>Git 仓")]
    S -->|"扫描过的页面（可选）"| P["公开行程页"]
```

几个 agent 跑在你的 App 里；服务保管行程，每条消息返回眼下适用的内容，并点名下一步交给谁。三个帮手在 Claude Code 里是子代理。我们测的那版 Codex（2026-11-13）不能按角色挑子代理，多数时候主 agent 自己做这几步，和普通聊天里一个 agent 做一样，照的是同一份 `flow`。7 个 MCP 工具里，一个接收每条消息；其余的查事实、提出和提交改动、读计划与历史。不连私有仓时，行程存在服务数据卷里的本地 Git 仓中。

**从一句话到存下的计划。** 改动过了服务的检查才会存下；被拒绝的改动，不会说成已经改好。改动带进了没人核过的外部事实（营业时间、时刻表、天气、票、定死的时刻）时，照你选的模式办（只问一次，一句话就能换）：主动（默认）当场就存，回答里说哪件没核，末尾一句：现在是主动模式，（接了公开页时）正在更新页面，想撤回直接回“撤回”（退回哪一版由助手看前后文定，拿不准会问你一句；头一次撤回后会提一次谨慎模式）。谨慎等你的下一条消息到了才存，问的时候给至多三个选项，每个说清后果、标出推荐、写明不回按哪个。存不拖慢回答：Git 副本和页面在后台更新。

```mermaid
flowchart TD
    A["你：“咖啡不去了，改去公园散步”"] --> B["turn 存下你的原话"]
    B --> C["先记成要求、偏好或事实，<br/>每条带着它出自哪句话"]
    C -.-> D["连到以前的决定；旧记录被取代或过期时，<br/>靠它成立的决定列出来复查"]
    C --> E["propose：改过的那一天的草稿"]
    D -.-> E
    E -->|"撞上必须项、已订的票或固定的时刻"| X["不存。回答里说这次没改成，<br/>并问你怎么办"]
    E -->|"没有冲突"| F["核对员核这份草稿"]
    F -->|"这次改动带进了没核的事实"| Y["主动（默认）：存下，说哪件没核、<br/>怎样撤回。谨慎：先不存，<br/>回答里给选项、每个说清后果"] -->|"你回话，或主动模式"| H
    F -->|"通过"| H["commit：新版本记下<br/>改了什么、谁改的、为什么"]
```

**两个场景。** 在路上，一句快问得到两段回答；在聊天 App 里，第二段在你回一句“继续”之后来，或在同一条回复里。做计划时，截图变成以后问得到的记录。两张图里，实线在 2026-11-12 与 11-13 用真实模型跑过（见[测试与限制](#测试与限制)），只有存这一步的主动一支只在测试用的宿主里跑过（GPT-6 Luna、GLM-5.3，2026-11-13），没在 App 里跑；虚线由自动测试覆盖。

```mermaid
sequenceDiagram
    participant U as 你
    participant M as 主 agent
    participant S as TripWright
    Note over U,S: 在路上
    U->>M: 我在车站，16:30 那班还赶得上吗？
    M->>S: turn（scenario quick）
    S-->>M: 第一段，按存的计划起草，时刻标明没核
    M-->>U: 第一段，马上发出
    M->>S: query，查这一程的车次
    S-->>M: 原句，带查过的时间窗和数据到哪为止
    M-->>U: 第二段，核过之后。先说和第一段的不同
    Note over U,M: 带截图做计划
    U->>M: 12 张攻略截图
    M-->>M: 每张图一行转写
    M->>S: turn（nature screenshot_extraction，带 record）
    S-->>M: 12 条记进记录，计划还没动
    U->>M: 新开一个对话。那家鱼汤店周几不开？
    M->>S: query（kind saved）
    S-->>M: 存下的那句话，标明是截图转写
```

## 直接用网站

1. 打开 [trip.guiming.net](https://trip.guiming.net)，用 GitHub 或 Google 登录。页面按浏览器语言显示中文或英文，也能自己切换。
2. 在网页上建一趟行程；或者把 `https://trip.guiming.net/mcp` 加进你的助手：Claude 里加自定义连接器，ChatGPT 里加自定义 MCP 服务器，Claude Code 里运行 `claude mcp add --transport http tripwright https://trip.guiming.net/mcp`。助手会打开一页，你登录后点 **允许** 就连上了，不用抄密钥。
3. 问一句：“用 TripWright：存了哪些行程？”网站和助手读写的是同一份行程。

## 自己部署一份

三步。你需要一台能跑 Docker 的电脑或服务器，或者一个 Railway 账号。基本部署不需要 GitHub 账号。

1. **把 [deploy/SETUP.md](deploy/SETUP.md) 交给你的编码 agent**（Claude Code、Codex 等）。它用 Docker（三条命令）或 Railway 起服务，并给你连接地址 `https://<你的域名>/mcp/<密钥>`。这个地址是唯一的登录凭据：拿到它的人能读写你的行程，要像密码一样保管。
2. **推荐：连 GitHub。** 这是两个分开的仓。私有仓存你行程的全部记录；不连的话，行程只存在服务器上。公开仓只放扫描过、给别人看的行程页，别的不放；要公开页就得连它。连上公开仓后，每趟行程默认都有一页，哪一趟不想公开可以单独关掉。每个仓 agent 跑三条命令，不用重启，命令在 SETUP.md 里。
3. **把地址加进你的 App。** 编码 agent 会替你加。在 Claude 和 ChatGPT 里，由账号主人在 App 设置里点 **添加**。然后问一句：“用 TripWright：存了哪些行程？”

**也可以在 Railway 上一键部署：** [![Deploy on Railway](https://railway.com/button.svg)](https://railway.com/new/template/tripwright)模板会构建这个仓，配好挂在 `/data` 的数据卷、公网域名和健康检查。部署就绪后，打开服务的 **Variables** 页，复制 `TRIPWRIGHT_ADDRESS`，它就是你的连接地址。然后接着做第 2、3 步。详见 [deploy/RAILWAY.md](deploy/RAILWAY.md)。

agent 只会请你做只有你能做的事：登录 Railway、输入系统密码、付款、点 **添加**。

## 连接你的助手

| 你在哪用 | 怎样连 | 回答 | 我们怎样测的 |
| --- | --- | --- | --- |
| Claude Code | `claude mcp add --transport http tripwright <地址>` | 两条消息：先发第一段，再发核过的第二段 | Claude Code 加 Claude Sonnet 5.5，连同几个帮手角色 |
| Claude（网页、桌面、手机） | 设置里加自定义连接器，认证选“无” | 你回一句“继续”后发核过的第二段，或在同一条回复里发：网页上测的 2 次，第一条回复里都已经带着查到的结果 | Claude 网页（Ultra 套餐，Fable 5.2，2 次对话）；Claude Sonnet 5.5 与 Opus 5.5 经 Claude API 的 MCP 连接器：和自定义连接器一样，由 Anthropic 的云端来连服务 |
| ChatGPT | 只能在网页版加：在“插件”里添加自定义 MCP 服务器。免费版加成了；每个会写入的工具运行前 ChatGPT 都问一次 | 先发第一段，你回一句后发核过的第二段；也可以改成一条，见下 | ChatGPT 网页（免费版，2 次对话）；GPT 模型经 Codex 测过 |
| Codex | `codex mcp add tripwright --url <地址>` | 没量过 | Codex 命令行加 GPT 模型：读过行程、改过计划 |
| Cursor 等其他 MCP 客户端 | 用同一个地址，走 Streamable HTTP | 看客户端 | 按各家官方文档配置 |

这是可以改的默认。部署时设 `TRIPWRIGHT_REPLY_FLOW=one`，两段就放进同一条回复（见 [deploy/README.md](deploy/README.md)）；这适合 GPT 一类模型，Claude 常会漏掉第一段。只有路上的快问才分两段。各家的账号限制、每个 App 的步骤和连接问题，见 [docs/CONNECT.md](docs/CONNECT.md) 与 [deploy/CLIENTS.md](deploy/CLIENTS.md)。

## 怎样用效果最好

**两种用法。** 在路上，随口问（“我在车站，下一班车几点”）：几秒内先给出按存好的计划答的第一段；计划里没有当天的东西时，先给一两句能确定的短消息和马上要查什么。然后给核过的第二段；存和更新页面在回答之后。做计划时，把要求和截图发过来：改计划之前，主 agent 先用你的原话记下来（计划没改成也不丢），并把它们连上你以前定过的事；改过的计划存之前核一遍。改动带进了没核的事实时（晚饭挪到一个没人查过那家店开不开门的钟点），主动模式当场存下、说清，回“撤回”就退回（退回哪一版由助手看前后文定，两种读法都说得通时问你一句）；谨慎模式先不存，等你的下一条消息到了才放行：助手可以先告诉你，你同意了再存。计划自己没填全的地方（两处之间路上要多久没人给），在回答里说明，不挡存。

**用能派子代理的 App。** 在 Claude Code 里，服务每一步点名该派哪个帮手（在 Codex 和 pi 里多数时候主 agent 自己做这几步，见 [deploy/CLIENTS.md](deploy/CLIENTS.md#helper-roles-in-each-app)）：主 agent 自己把你的话整理成记录并连上你以前的决定；查证员核每件事实，有还没买的票时另查票价与优惠；核对员在改过的计划存下之前核一遍。11-19 起记录是主 agent 那一次 turn 里的一步，不再单派整理员，新要求和它要的计划改动走同一份草稿。网站由服务自己更新。路上的快问由主 agent 自己查，这是设计（你问，它直接答；后台的查证员可派可不派）：Claude Code 用 Sonnet 测的 3 次，都在约 15—20 秒内答完，答得都对。

**普通聊天也能用。** 在 ChatGPT 或 Claude 的聊天里，一个 agent 依次做各个角色：服务按场景给它先后（`state(view="role", role="single")`）和每个角色的步骤。核过的回答在你回一句“继续”之后来，或在同一条回复里；服务每条消息都会把眼下适用的要求带回去。

**截图很多时。** 两家每条消息都是约 20 张（ChatGPT：每条 20 个文件、每张 20 MB，免费版每天 3 次上传；Claude：每条 20 张、每张 10 MB、最大 8000 × 8000 像素）。每次 20 张以内分批发。两家聊天能收的格式里都没有 zip，所以别压缩成 zip 再发；要缩小体积，就把图片存小一点、截图时少截空白，每张在限额内就行。更多的话，在 iPhone 的“文件”里存进一个文件夹，交给 Claude Code 或 Codex 读。

## 看示例

[examples/trip-2026-10-central-europe.yaml](examples/trip-2026-10-central-europe.yaml) 是一趟真实的 8 天行程，根据主人已经公开的页面整理而成，另加一页旅行实录（主人在路上说过的话）。在自己电脑上生成它的 10 个页面（需要 Python 3.11+ 和 [uv](https://docs.astral.sh/uv/)）：

```bash
uv sync --extra dev
uv run python -m tripwright.site.example examples/trip-2026-10-central-europe.yaml out
```

打开 `out/index.html` 即可，页面上有 EN / 中文 切换。`out/log.html` 是旅行实录：我在路上说了什么、当时怎样处理、TripWright 现在怎样对待这类话。更多展示见[项目主页](https://zlxdengtianhei.github.io/tripwright/)。想看程序对一趟虚构行程的输出，运行 `uv run tripwright demo`。

## 测试与限制

- **经 API 用 Claude 测（2026-11-12）。** Anthropic 的云端经 Claude API 的 MCP 连接器连一份测试部署，用中英文跑十种对话：第一次用；路上的问题；挪晚饭并记下过敏；存三张截图，再在新对话里找回；做计划时提一条新要求。Claude Sonnet 5.5 过了 48 次里的 45 次，Claude Opus 5.5 6 次全过。每次都从一份新起的服务和一趟虚构行程开始。Opus 做计划的 2 次都先记下要求，再停下来问用户，因为计划里晚饭到散步之间没留路上的时间。Sonnet 做计划的 12 次里有 2 次改了计划，却没先把这条请求记成要求；消息本身照样存着。
- **在 Claude Code 里连同帮手角色测（2026-11-12，Claude Sonnet 5.5）。** 一次发 12 张截图：3 次都由需求整理员读图转写，主 agent 照它的转写把 12 张都存下，12 张都找得回。改计划：新要求 6 次都在改计划之前记下；改过的计划都在核对员核过之后才存。一句话的小改动，主 agent 有时自己记下要求，不交需求整理员（3 次里 2 次）；两种做法都记对了。
- **在 Claude 网页和 ChatGPT 网页上测（2026-11-12 与 2026-11-13，每天各 1 次对话，中文，虚构行程）。** 两家都读出了存着的行程，路上的问题都从服务取答案、没用网页搜索，都挪了晚饭、记下了过敏。11-12 两家都是先把挪过的晚饭存下，存完才说新钟点那家店开不开门没人核过。11-13 在会等用户的服务上（谨慎模式，当时只有这一种）重测：两家都先说哪条没核并问你，回了“可以，照这样存”才存晚饭；ChatGPT 那次，服务先把过敏单独存成一版，回话后再存计划。ChatGPT 的“可疑指令”警告 11-13 没出现。路上那一问：11-12 Claude 核过的那段在回“继续”之后来，ChatGPT 分两段答；11-13 两家都没请你回“继续”：Claude 在同一条回复里先按计划答、再核，ChatGPT 没给最晚时间，反问是哪家真实的画廊。服务能查的只有一条：提出改动之后，`turn` 又收到一条文字不同的新消息；它读不到助手对你说了什么，也判不了那条消息是不是同意。11-13 在测试用的宿主里：9 次对话（GPT、GLM、Claude Fable 5.2 各 3 次）都没有在用户的下一条消息之前存下；回话后 8 次存下，1 次的草稿被另一项检查拒了。主动模式与问话里的选项比这几次测试新，还没在 App 里跑过。
- **快问里你在哪。** 助手把一句带着存过的地名的问话（“机场能不能进去”）当成你的所在地传过来、而话里没说你已经在那里时，路上快问的第一段两处都说，按计划里你这时在的地方算，并请你已经在问的那处时回一句。这一条有中英文的自动测试（2026-11-13），还没用真模型重跑。
- **11-19 起怎样记录。** 上面这些跑测用的都是单独的需求整理员；11-19 起改由主 agent 在 `turn` 里自己记下这条消息说的东西（三个角色：主 agent、查证员、核对员）。下面的读数是当时的，照原样保留。
- **另外测过：** Codex 命令行加 GPT 模型；在测试用的聊天宿主里测 GPT、GLM 和 Kimi；MCP 官方的一致性检查；约 1600 个自动测试。
- **部署。** 一次测试里，由低成本模型只照 SETUP.md 操作，从第一条 Docker 命令到服务就绪用了约 13 秒。在 Railway 上，用真账号跑过，上传后 59 秒就绪。用部署钥匙连私有 GitHub 仓、把旧版装好的服务升级到新版，都在真实服务器上做过。
- **行程页。** 连上公开仓本身不发任何页面：计划存下后，助手问一次这趟要不要发，并说清会公开什么（计划原样，含住址、同行人名字、住处、查到的班次和人数，公开在 GitHub 的公开仓库和公开网页上）；你说发才发。扫描只拦密钥和令牌、银行卡号、证件号、订单号和取票码，扫到就这一版整版不发。要撤掉某一趟，在它的 `share.yaml` 里写 `off: true`；想照旧把人名换成代号、住处只写城区，写 `redact: true`。
- **交通数据** 来自 [Transitous](https://transitous.org/sources/)、[Open-Meteo](https://open-meteo.com/) 和 [Nominatim / OpenStreetMap](https://www.openstreetmap.org/copyright)，主要是时刻表，不是实时数据；Transitous 没有的地区，可以自己跑一个 MOTIS 喂这个地区的时刻表（[docs/transit-sources.zh-CN.md](docs/transit-sources.zh-CN.md)，[English](docs/transit-sources.md)）。覆盖范围不是全球；时刻表数据何时到期，只有奥地利能识别。服务默认每滚动 24 小时最多向 Transitous 发 720 次路线请求。票价服务不查：它给预填好的 Skyscanner、Google Flights、Booking.com 比价链接，并记下 AI 应用查到的价格和查价时刻。详见 [docs/DATA_SOURCES.md](docs/DATA_SOURCES.md)。
- **隐私。** 你的行程和消息存在服务所在的地方：自己部署的存在你的服务器上，用网站的存在网站的服务器上。Git 托管方、客户端 App 和各数据来源，按各自的条款处理数据。日志里可能留有消息正文，要限制谁能读日志。不要把没审过的个人行程或密钥放进公开仓。

## 文档索引

- [deploy/SETUP.md](deploy/SETUP.md)：交给编码 agent 的部署步骤。[deploy/README.md](deploy/README.md)：配置与 Docker 参考。[deploy/RAILWAY.md](deploy/RAILWAY.md)：Railway。
- [deploy/CLIENTS.md](deploy/CLIENTS.md) 与 [docs/CONNECT.md](docs/CONNECT.md)：各 App 的连接步骤；不起服务的本机模式。
- [docs/FORMAT.md](docs/FORMAT.md)：行程仓的格式。[docs/DATA_SOURCES.md](docs/DATA_SOURCES.md)：数据来源。
- 测试：`uv run pytest -q`。

## 许可

代码采用 [MIT 许可](LICENSE)。上游数据和服务条款另行适用；MIT 许可不授予 Transitous 公共 API 的商业使用权。
