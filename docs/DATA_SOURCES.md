# 数据来源与限制

**默认真实数据来自 Transitous、Open-Meteo 和 Nominatim。** 交通主要是时刻表，覆盖与日期都有边界；没有查到某班车不等于没有车。能查明的稳定事实由 agent 查好，无法取得的实时信息才在回答末尾给出 App、搜索内容、操作与链接。

**English.** TripWright uses Transitous for transport, Open-Meteo for weather, and Nominatim for geocoding. Transport results are timetable-based unless a leg is explicitly marked as live. Coverage and validity checks are partial, not worldwide guarantees. Where Transitous has no data or no real time for a region, a deployment can run its own MOTIS with that region's GTFS and GTFS-RT ([transit-sources.md](transit-sources.md)); Wiener Linien and VAO adapters are not implemented. Provider terms apply independently of the project's MIT license. For fares the service has no price source of its own: `query(kind="links")` builds prefilled search links without any network call (Skyscanner and Google Flights; Omio and FlixBus for trains and buses between the European cities in `render/ground_cities.yaml`; Booking.com, Airbnb, Hostelworld and Vio for stays), and a price the app found is recorded with the time it was found and counts as current for 12 hours. Official fare connectors (Kiwi.com, trivago, lastminute.com, Skiplagged and others) are added to the AI app, not to the service, which never calls them; which ones to add depends on the app ([fare connectors](#比价连接器按运行环境推荐)). What each kind of app can do, and what a deployment of the service cannot do, is in [What each app can do](#各运行环境能做什么).

自己运行的 MCP 服务只有设置 `TRIPWRIGHT_PROVIDERS=live` 才使用这些真实来源；未设置时是虚构数据。多人网站反过来：不设置就用真实来源，`synthetic` 只供演示。命令行 `tripwright query` 默认选择 `live`。所有结果都应保留来源与是否虚构的说明。

## Transitous：交通时刻表

[Transitous](https://transitous.org/) 汇集开放交通数据，公共 API 不需要密钥。TripWright 使用它查询车次、发到时刻与换乘，把每一程和查询窗口写成服务端句子，供宿主照抄。车次带有明确实时标记时按标记说明；否则写“按时刻表，不是实时”，不承诺晚点、站台或临时停运信息完整。

### 公共 API 的条款与本项目实现

部署前阅读 [Transitous API 条款](https://transitous.org/api/)。按本项目记录的条款，公共服务供开放源码、非商业、轻量使用；多用户、自动化或更大量调用应先与维护者商量。需要商业或大量使用时，另行取得安排或部署自己的数据服务，不能从 MIT 代码许可推出公共 API 的使用权。

本项目的真实网络客户端：

- 默认在**滚动 24 小时内最多发出 720 次路线请求**，包括 `/plan`、`/one-to-many`、`/one-to-all`；不是每天零点清零。
- 通过共用文件保存路线请求计数，默认 `~/.cache/tripwright/transitous-routing.log`，可用 `TRIPWRIGHT_TRANSITOUS_USAGE` 指定位置；同一用户的进程共享该文件。macOS／Linux 使用文件锁，Windows 没有同等锁保证。
- 地名查询不计入这 720 次。一次用户提问可能触发多次路线请求，不能把 720 次当成 720 次提问，也不承诺“一次排程最多两次”。
- 达到限制时返回 `ROUTING_BUDGET_EXCEEDED`。`TRIPWRIGHT_TRANSITOUS_ROUTING_PER_DAY` 可改本地上限，但改变配置不会放宽上游条款。
- 请求携带应用名、版本与项目地址作为 User-Agent。`TRIPWRIGHT_USER_AGENT` 可替换为部署者自己的识别与联系信息。

展示交通结果时保留 [Transitous 数据来源链接](https://transitous.org/sources/)与 **© OpenStreetMap contributors**。具体数据集仍有各自许可。

### 覆盖与有效期

覆盖说明来自仓内的 `transitous_coverage.json`，由 Transitous 全部数据集清单生成；当前快照读取于 2026-11-01，包含 143 份清单。它是随项目维护的快照，不是每次提问都会自动刷新的全球覆盖保证。

- 各地区站点按来源标识归到数据集；能查到的线路不限于奥地利。
- **日期规则目前只有奥地利一条。** 已知年度数据按 12 月第二个星期六结束；例如当前 2026 年数据从 2026-12-13 起可能需要新时刻表。这个日期不是全球固定换季日，数据更新后也会改变。查询触及未覆盖日期时会给出说明，不说“没车”。
- **地区缺口目前只画出了克恩顿本地巴士。** 当端点落在该区域时，会说明本地巴士未覆盖；这不表示火车也没有。
- 奥地利及克恩顿区域轮廓是近似值，边界附近可能识别不准。其他国家或地区的缺口、有效期可能尚未识别出来；没有提示不等于完整覆盖。
- 路由返回的是找到的走法，并非穷尽所有班次。只有查询范围与后续班次有支持时，才可说“最晚”“末班”或“之后没有”；一次空结果不能支持这些结论。

维护者可以用 `python -m tripwright.providers.coverage refresh <数据集清单检出目录>/feeds --commit <提交号>` 更新快照。只更新代码或重新查询，不会自动取得新的清单快照。

## 能给什么，剩下的在哪里查

| 事项 | TripWright 当前能给什么 | 拿不到时怎样处理 |
| --- | --- | --- |
| 线路、目的地、按时刻表的车次和换乘 | 在查询窗口与数据覆盖内直接查好，逐程写准 | 覆盖不足如实说明，不把可查事实全部推给用户再核 |
| 晚点、站台、临时停运 | 仅保留上游明确提供的标记，不保证完整实时覆盖 | 末尾给运营方 App 的搜法与链接；奥地利常用 ÖBB App，德国 DB Navigator，瑞士 SBB Mobile |
| 换季后的日期、缺失数据集 | 已知时写出有效期或覆盖限制 | 去运营方 App／官网查目标日期；结果为空不等于没有车 |
| 餐馆、场馆的营业规则 | 保存的地点资料；宿主读取店家／场馆官网页面后用 `query(kind="web_evidence", type="opening_hours", target=…)` 记下原句与来源，propose／commit／recheck 按绑定自动认上，无需再手工挂进 `evidence_ids`（摘要、抓页未找到原句或连接器均不算核过） | 找不到可靠页面就说明未知，提供已核实的官网或询问方式 |
| 订位、余位、门票库存、按需巴士预约 | 没有通用的预订或库存接口 | 去服务商的官方预约入口，或询问工作人员；不编余位、电话或操作按钮 |
| 票价与票能否使用 | 预填比价链接＋宿主查价、记查价时刻（见下节）；保存的票务资料、可核实的运营方规则 | 不承诺完整实时票价；记下超过 12 小时的票价算过期，要重查；必要时去运营方购票入口查询 |

工具的 `how_to_check` 把软件名、搜索词、出发时间、步骤和链接与交通事实分开。回答在最末一节“怎么查、怎么问”使用这些内容。需要问人时先给一句起草邀请；用户要了，再提供英语与当地语言，可按需加其他语言。用户在 App 或现场看到更新后，可以告诉 agent，由它按有来源的实况记录。

## 票价：比价链接与查价时刻

Skyscanner、Omio、Booking.com、Google Flights 这类比价站的数据接口只给签约的商业伙伴，个人部署拿不到（2026-12-12 查）。所以服务端不查票价，只做两件事：

- **预填比价链接** `query(kind="links")`：机票给 `legs`（每程 `{from, to, date}`，IATA 机场或城市代码，或城市名、机场名：带一个大写代码的地名如 `Newark EWR` 按 `EWR` 读；光写地名时服务查随代码签入的地名表 `render/flight_places.tsv`（来源、改动与署名见下文“机票地名表”），城市名给城市代码（`London` → `LON`），机场名或机场自己的词给机场（`London Heathrow`、`Stansted`），返回的 `codes` 写明每个名字用了哪个代码；同名的两城大小相近（`Birmingham`）或认不出时拒收，并列出候选或最接近的名字，不同国家的加国家代码可选定（`Birmingham, GB`），同一国家的照列出的代码选；全大写的名字（`NEW YORK`）也按名字查，四个字母的先查表（`ROME` → `ROM`），同名两地的名字全大写、全小写也照样拒收（`SAN JOSE`、`LEON`）；日期 `YYYY-MM-DD`，只定了月份时写 `YYYY-MM`），火车大巴给 `legs` 并在每程写 `by: "ground"`（`bus`、`train`、`coach` 也算）（城市写名字，如 `{from: "Paris", to: "Vienna", date: "2027-03-15", by: "ground"}`，每程各搜一次），住宿给 `place`、`checkin`、`checkout`；可加 `adults`、`rooms`、`currency`。返回的每条链接写明网站、填好了什么、格式出处：

  | 网站 | 给什么 | 格式出处 |
  | --- | --- | --- |
  | Skyscanner | 单程、往返用当天结果页；开口程（如飞进纽约、从波士顿飞回）用多程页；单程、往返另给整月价格页 | 官方文档：[Affiliates Link API](https://developers.skyscanner.net/docs/referrals/flights-parameters) |
  | Google Flights | 单程、往返一条；开口程每程一条 | 常见格式，Google 没有文档 |
  | Booking.com | 住宿搜索结果页 | 常见格式，Booking 没有公开文档 |
  | Omio | 火车、大巴、航班一起比的当天结果页（按 Omio 的城市名搜） | 官方文档：[Omio 联盟工具页](https://www.omio.com/affiliate/search-widget)的跟踪链接模板，取其中不带联盟编号的那层 |
  | FlixBus | 大巴当天结果页（国际站，欧元） | 常见格式，FlixBus 没有文档；城市要用 FlixBus 的编号 |
  | Airbnb | 住宿搜索结果页 | 常见格式，Airbnb 没有文档 |
  | Hostelworld | 青旅搜索结果页，只给有编号的城市 | 常见格式，Hostelworld 没有文档；不带城市编号时落到 404 |
  | Vio | 酒店比价结果页（多家订房站的价），只给有编号的城市；页面上的价缺省按晚 | 官方文档：[Vio 白标集成页](https://developers.vio.com/docs/White-Label/integration.html)的 DeepLinks 一节；城市编号取自 Vio 公开 sitemap 里各城市页；按名字或经纬度搜会跳回首页 |

  火车大巴、Hostelworld 与 Vio 要城市编号，服务随代码带一张表 `src/tripwright/render/ground_cities.yaml`（由 `scripts/build_ground_cities.py` 生成，共 657 座城市、511 座带 FlixBus 编号、636 条 Omio 火/巴车站名、34 座带 Hostelworld 编号、10 座带 Vio 编号；每条写 `country` 国家码、出处与读取日期 2026-12-14）。表的范围与筛选规则：① **国家与地区**：覆盖 44 个欧洲 ISO-2 国家码（`AL`、`AD`、`AT`、`BE`、`BA`、`BG`、`HR`、`CY`、`CZ`、`DK`、`EE`、`FI`、`FR`、`DE`、`GR`、`HU`、`IS`、`IE`、`IT`、`XK`、`LV`、`LI`、`LT`、`LU`、`MT`、`MD`、`MC`、`ME`、`NL`、`MK`、`NO`、`PL`、`PT`、`RO`、`SM`、`RS`、`SK`、`SI`、`ES`、`SE`、`CH`、`UA`、`GB`、`VA`，不含俄、土）；按国家码与 Omio `inEurope=true` 筛选，因此包含西班牙国码 `ES` 下 Omio 有站的休达（Ceuta）与加那利群岛 4 城（Las Palmas de Gran Canaria、Santa Cruz de Tenerife、San Cristóbal de La Laguna、Telde）。② **城市清单**：保留原有手工 34 城（含 Hostelworld/Vio 编号），再并入 [GeoNames](https://www.geonames.org/) [`cities15000.zip`](https://download.geonames.org/export/dump/cities15000.zip)（[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)）里非城区（`feature_code != PPLX`）、人口 ≥ 10 万或人口 ≥ 7.5 万且为省/郡以上行政中心（`PPLC`/`PPLA`/`PPLA2`）、并在 Omio 接口 35 km 内有火/巴站点的城市；排除在 `flight_places.tsv` 中指向另一国家的同名城（如 `Aachen` 对应荷兰 `MST`、`Preston` 对应美国机场）及撞异国 3 字母 IATA 码的条目。③ **别名与 FlixBus**：20 语种（含拉丁语与 `zh`/`zh_TW`）Omio 译名均须同时获 GeoNames `alternateNames`（去除中文行政尾字后亦计）或同国 `flight_places.tsv` 城市名佐证；非本城原名的译名别名若正好是 GeoNames `cities15000.txt` 中另一国家一座非城区城市的主名/ASCII 名（如 `valencia` 下的法国城 `Valence`、`vienna` 下的法国城 `Vienne`、`toulouse` 下的西班牙城 `Tolosa`），不收；同时剔除行政区词缀（`kommune`/`község`/`Municipality`/`Comune`/`Municipalité` 等）、地标名、混写/残缺串与跨国 `flight_places.tsv` 冲突别名；FlixBus 编号须同国、35 km 内且返回城名（忽略括号限定如 `Freiburg (i.Br.)`、`Offenbach (Main)`）与本城一致，每个 UUID 只挂一座城。④ **车站与认法**：从 Omio `positions/suggest` 收录同城主要火/巴车站（`type=="station"`，排除机场、裸站名与通用 `<City> Station`），每条带 `source`；`links` 地面段先在 657 城与 636 条收录站名里做去大小写、重音、空格与连字符后的逐字精确匹配（可选带 ISO-2 国家码限定如 `Florence, IT`），未命中且不含逗号时仅对原有 34 城照 `main` 原有 90 个拼写（表中 `prefix_names` 字段）保留首词车站回退（不比 `main` 宽也不比 `main` 窄，绝不扩到新增城市或这 34 城新增的外文译名，也不进 `fare` 认法）；`fare` 的 `from`/`to` 只认表内城市与收录站名，不用首词规则；途中过夜落在收录站名上时（如 `Basel SBB`、`Antwerp-Central`）展示其所属城市名并按城市查坐标。空串或纯空白起讫地直接拒收；表里没有的城市、未收录站名、裸站名或机场名，火车大巴那一程不再整条报错，而是记进返回里的 `unlinked`（写明哪一端缺搜索号、请到运营方网站搜），同次调用里的其他段、住宿链接与途中过夜提醒照常返回；仅覆盖 Omio 未覆盖 FlixBus 的城市（如 `Galway`）只出 Omio 链接，Hostelworld 与 Vio 仅对有编号的城市出链接。Omio、FlixBus、Airbnb、Hostelworld、Vio 的格式 2026-12-12 各用虚构行程打开过，页面上起讫地（或地名）与日期确实填好了；FlixBus 的往返写法、Omio 按编号搜或按表外原文搜的写法没实开核到，没用。

  途中过夜：`legs` 里一程到了某地，下一程过一两晚才从那里走（城市和它的机场算一地，如 `Paris` 与 `CDG`，同一晚到同城不同机场只列一次；飞机段里的地名按机场算，地面段里的按城镇本身算；同一地里换机场的一段不算到也不算走），返回在 `kind` 之后加 `stay`：那一晚的地点、入住与退房日、填好的 trivago 调用（经纬度取那座城的中心，来自随代码签入的 `render/city_coords.tsv`，见下文“城市坐标表”；表里没有的地方留尖括号给宿主填，步骤也改说先填经纬度）、住宿链接和记价的 `claim`；`stay.say` 写成回答前必做的一步：先查这一晚的房价、记价，总价算进这一晚，不改成问用户要不要查，只有其实第二天才到、凌晨才到或在车上、机场过夜时才跳过并说明。算的不只是这一次的 `legs`：同一趟行程在当前会话 12 小时内送过 `links` 的段（按 `(租户, 行程)` 分开记在服务进程内存里，不存：建了行程目录并切换行程时完全隔开，哪怕日期重叠也不串；没有行程目录时只按当前日期或 14 天内的日期连通段过滤，日期相隔 ≤14 天的两趟仍可能连在一起，建了行程目录才完全隔开）、和现行票价证据带的结构化 `from`＋`to`＋`date`（没带 `from`/`to` 时退回读 `claim` 里写的那一段：“VIE→CDG 2027-06-18 …”，取第一个代码到最后一个代码、第一个日期；往返票只取去程，即 `return`、`+`、“返程”之前的部分）合起来算；记票价时这几段若算出一晚、而那一晚还没有记过房价（带了结构化 `place` 与 `date` 的房价只消那座城那一晚；没带 `place` 时，一条写了住宿字样与入住日、没有航线的票价证据按日消），记价返回在 `say` 之后加 `stay`，`say` 末尾加一句提醒；每次记价都这样，直到那一晚的房价记上。存下的计划里出行块跨夜、而那一天没有 `base`、也没有住宿预订时，价格题 `turn` 的 `fares` 块第二步写同样的话。宿主给夜里坐车或红眼航班、晚一天才到的一段写上 `arrive`（到达日，YYYY-MM-DD，不早于那一段的 `date`；参数表里列着）时，到达前的夜算“打算在车上（飞机上）过”：`stay` 里这样标（隔两晚到就列两晚），并写明前提：宿主已核到这一程的班次和到达时间，这一晚就不用订房；没核到，就把“前一天到、住一晚”当另一条路，照常查这一晚的房价、记价（这一晚也带 trivago 调用、住宿链接和 `claim`，`stay.record` 照常给），回答里两条路并列。只送这一程、后面没有离开的一程时也这样列，括号里不写哪程走。记价返回不为这样的夜反复提醒。到达那天起照常算之后的夜：入住日是到达日，晚数上限与“计划已有住处”都按到达日算。下一程在到达日之前就走（出发当天走也算）时，照样标在车上，只请宿主先和用户核日期，不带查房价的步骤、trivago 调用和记价模板；冲突的每一程只报一次（links 或记价返回里先遇到的那次，这次调用送来的那程照报），新的冲突照报。同一段先不带 `arrive`、或换个写法送过，再带 `arrive` 送一次，以带的为准；同一段两次带的 `arrive` 不同，以后送的为准。`arrive` 只认这个字段，不读用户的话；不是完整日期、早于出发日、或那一段的日期本身不完整，拒收；等于出发日不算夜车。只看日期与地点，不看时刻（凌晨才到、车上或机场过夜由宿主判），不调模型；超过两晚算目的地，不加；出发地（最早一程的起点）不算。

  链接由服务本地拼出：不联网，不占 Transitous 的 720 次，不存证据。这些链接都没在手机上打开过；Skyscanner 的链接按文档先 301 跳到结果页，我们的机房地址被它拒绝（403），落地页没看到。部署者自己有 Skyscanner 联盟编号时可设 `TRIPWRIGHT_SKYSCANNER_PARTNER_ID`，链接带上 `mediaPartnerId`；不设就不带。服务自己不读这些页面。能在用户自己的 Chrome 里开浏览器的 AI 应用（例：Claude Code 连着 Chrome、Claude 桌面开了 Claude in Chrome），查证员可以打开 Skyscanner、Booking.com 的结果页读价，读到的价记成 `fare`、`read_from="page"`；遇到验证码由用户自己点。Skyscanner 的条款不许未经授权的自动程序读取；这一路是用户在自己的浏览器里让 AI 代看，算不算授权由用户自己判断。从服务器上抓不行：2026-12-12 从我们的机房地址用一条虚构行程打开，Skyscanner 跳到验证码页，Booking.com 回的是人机验证页。
- **票价证据** `query(kind="web_evidence", type="fare")`：宿主在页面上或从连接的查价工具读到的价格，原句连同币种记进仓，时刻由服务记。可选带上 `date`（`YYYY-MM-DD`，机票、车票写那一程出发日，房价写入住日），机票、车票另可带上 `from` 与 `to`（这一程的出发地与到达地：城名、机场或城市 IATA 码、地面城市名及表中收录的 Omio 车站名如 `Amsterdam Centraal`、`Roma Termini`、`Basel SBB`，只按表逐字认、不做首词截断；没对上服务地名表的表外小城、未收录简写站名、裸站名或未消歧同名城不再整条拒收丢价，而是原样记下并在返回的 `unmatched` 写明哪一端没对上，也不按首词把未对上的名字猜成别城算过夜），房价另可带上 `place`（房价所在的城名或 IATA 城市码，照 `links` 认法；表里没有的雪场、小城、站名或未消歧同名城同样不再整条拒收丢价，而是原样记下并在 `unmatched` 写明，且不按首词把未对上的名字猜成别城错消过夜提醒）：带了 `date` 时行程日期门只核它、不看原文里的日期；带了 `from`＋`to`＋`date` 时这一程直接由字段算进会话里的段，不再从 `claim` 文字里读；带了 `place`＋`date` 时途中过夜提醒只消那座城那一晚；都没带照旧从原文认。票价按小时变，12 小时后标“已过期，要重查”，不再当成现价；入场费、通票这类固定价格仍用 `type="price"`，30 天。服务不去抓票价页：结果页按每次搜索生成，原句在抓到的页面里找不到，服务也不替用户访问比价站。从连接的工具查到的，加 `read_from="connector"`，`url` 填它给的订票链接。Virail 给的 Awin 跳转链接（`www.awin1.com/cread.php`）里包着完整的 FlixBus `/search` 页（`ued` 含出发城、到达城与真实日期）时，服务存那一页；Awin 链接缺 `ued`、目标被截断不是完整 FlixBus `/search` 页（如 `https://shop.global.flixbus.com/sea`）或缺少城市/日期，以及 Omio 预填链接（`omio.com/links/<编号>`）缺出发地、到达地或有效 `departureDate`，或带签名串的 Omio 链接（`omio.sjv.io` 或 `omio.com/links/<签名串>`）签名串不全或属于可识别的自编坏路径（注：结构完整、签名长度对得上的假 token 离线验不了，照存），不再拒收丢价：票价照收、坏链接不存，仅在结构化 `from`、`to` 与 `date` 齐全且起终点匹配服务地面表（逐字城名/收录站名，或“已知城名＋固定白名单站名后缀”如 `Hbf`、`Hauptbahnhof`、`Ostbahnhof`、`Centrale`、`Centraal`、`Gare`、`Station` 等；不恢复首词截断，未入表后缀如 `London St Pancras`、`London Ontario` 不认）时换成服务自己的预填搜索页并在回执（`link_note` 与 `summary`）写明原因；缺结构化 `from`、`to` 或 `date` 时不从 `claim` 原文猜起终点与日期，票价照收、不带链接并在回执说明（要链接请调 `query(kind="links")`）；起终点不在服务表内时同样不带链接照收（票价去重统一按报价规范化后整串相等判同一笔——只合并连续空白、大小写与末尾标点（句点、逗号、分号），不从文字里认金额、也不比子串，真实页面、服务预填页与无链接记录规则一致；无链接记录仍须同源同 `claim`。不同价格绝不误并，同价换写法如 `price 24.99 EUR` 与 `24.99 EUR` 会保守分存为两条、各自 12 小时过期；非 `fare` 证据的去重规则不变）。`links` 给的完整 Omio 预填页（`omio.com/links/<编号>?departurePosTerm=…&arrivalPosTerm=…&departureDate=…`）不在此列，照存。改写后的链接和宿主给的链接一样，只收 http、https。别的链接照原样存。（2026-12-15：一次重放里宿主记下的 21 条地面票价有 9 条链接打不开，多是抄长链接时截短或抄错；随后跟进改为坏链接换预填页或不带链接照收，避免被拒后宿主不再重记而丢价。）记下的票价返回 `cite`：站点、查价时刻（行程时区）、链接连成一段，宿主写价时照抄在价后。

## 比价连接器：按运行环境推荐

这些是比价站或订房、航司自己出的 MCP 连接器，直接返回实时价和订票链接。它们加在 AI 应用里，不加在 TripWright 服务上；服务端不调它们。查证员的做法是：已连的先用，再给预填链接。加不加、加哪几家，看你用的是哪种 AI 应用（下一节的表）。

下表 2026-12-12 查（出处：各家在 [Claude 连接器目录](https://claude.com/marketplace/connectors-plugins?categories=travel)的条目与自己的文档）。“实测”是我们从服务器上发 MCP 握手、再用虚构行程（伦敦→巴黎 2027-03-15；巴黎 2027-03-15 至 03-18、2 人）调一次搜索的结果。

**不用登录、实测调通的（推荐先加）：**

| 连接器 | 地址 | 查什么 | 实测 |
| --- | --- | --- | --- |
| Kiwi.com | `https://mcp.kiwi.com` | 机票：价格、经停、行李、订票链接 | 调通：伦敦→巴黎 15 条，首条 “52 EUR” |
| trivago | `https://mcp.trivago.com/mcp` | 住宿：多家订房站的价 | 调通：巴黎一家 “€213/晚、€640/住期”；一次返回约 394 KB，带图片和排版要求 |
| lastminute.com | `https://mcp.lastminute.com/mcp` | 机票，另有酒店与机票加酒店 | 调通：“total_price 46.18 EUR” |
| Skiplagged | `https://mcp.skiplagged.com/mcp` | 机票、酒店、租车 | 调通：“€36 … Nonstop, easyJet”，注明价格由美元折算、是约数。它含“隐藏城市”票（中途下机），违反航司条款，用到时要告诉用户 |
| ALL Accor | `https://mcp.dams.aws.accor.com/green/v1/mcp/apps` | 只有雅高旗下酒店 | 调通：一家四星 1281 EUR（整个住期，含税） |
| Super.com | `https://www.super.com/travel/mcp` | 酒店 | 调通，但没有人数参数，币种固定美元 |

**火车、大巴（2026-12-15 加，不用登录、不用 key，实测调通）：**

| 连接器 | 地址 | 查什么 | 实测（从服务器上，虚构行程 2027-03-17） |
| --- | --- | --- | --- |
| Virail | `https://virail.ai/mcp` | 火车、大巴，另有机票、轮渡、拼车；欧洲为主，多家运营方一起比。工具 `search_transport` 给价、时刻和订票链接 `bookingUrl` | 调通：维也纳→慕尼黑、巴黎→里昂、米兰→罗马都给了价和订票链接；一班 FlixBus 的价与 FlixBus 自己的查价一致，4 班 Frecciarossa 里 3 班与 Trenitalia 自己的查价一致 |
| OUIGO | `https://mcp.ouigo.com` | 只有 OUIGO（法国低价高铁）。工具 `journey_search` 给价和预填车次的 `deepLink` | 调通：巴黎→里昂，一班 19 €，与 Virail 给的一致 |

用 Virail 时有三点（2026-12-15 实测所见；价格题 `turn` 返回的 `fares` 查价步骤和查证员角色的查价一节里只写了第二点，另两点在没有提示的重放里没出过错）：城名用英文（例：`Vienna`；德语 `Wien` 曾被认成 Wiener Neustadt），拿不准先用它的 `resolve_place` 核对；第一次查询常在约 10 秒处断掉（5 对城市里 4 对），等 15—20 秒原样再发一次就回；有的条目 `price` 是 0，算没价。它一次只回最便宜的 10 条，要看全部，用它的 `open_full_results` 给用户链接。记价照上面的写法：`read_from="connector"`，`url` 填 `bookingUrl`（OUIGO 是 `deepLink`）。`links` 的火车大巴那几条也提一句：宿主工具里有 Virail 的 `search_transport` 时先用它查价。

各 AI 应用怎样加（三家都没在 AI 应用里实测过加 Virail、OUIGO；上面的“调通”是从服务器上直接发 MCP 请求）：

- **Claude Code：** `claude mcp add --transport http virail https://virail.ai/mcp`；OUIGO 同样，把名字和地址换成 `ouigo https://mcp.ouigo.com`。命令写法照 `claude mcp add --help` 核过，没实测连上。
- **Claude 网页（claude.ai）：** 设置 → 连接器 → 添加自定义连接器，填地址，认证选“无”（Virail、OUIGO 各自的说明页都这样写：[Virail](https://virail.ai/mcp-setup)、[OUIGO](https://www.ouigo.com/fr-en/infos-pratiques/mcp-ouigo)）。没实测。
- **Gemini CLI：** `gemini mcp add --transport http virail https://virail.ai/mcp`。命令写法照 `gemini mcp add --help` 核过，没实测连上。

**官方、不用登录，从服务器上连不上、在 Claude 网页里能用的：** Booking.com（`https://demandapi-mcp.booking.com/v1/mcp/8132308`，它的文档写不支持 Claude Code）、Expedia（`https://www.expedia.com/mcp`）、eDreams、Rome2Rio（火车、大巴、路线）、Turo（租车）、Wyndham、Uber。2026-12-12 从我们的机房地址握手都被网站防火墙拦下（403 或 406）；在 Claude Code 或你自己服务器上的程序里，大概率连不上。2026-12-13 在 Claude 网页（claude.ai）实测：7 家都在连接器目录里，都不用登录、一键加上，由 Anthropic 那边去连。各家用虚构行程调一次的结果：

| 连接器 | 在 claude.ai 实测（2026-12-13） |
| --- | --- |
| Booking.com | 调通：维也纳 3 晚 1 人，正文给了三家的总价与每晚价 |
| eDreams | 调通：伦敦—巴黎往返查到 15 个行程，但价格只在聊天里的卡片上，回答正文读不到数 |
| Rome2Rio | 调通：巴黎到伦敦的四种走法；班次的票价在卡片上 |
| Turo | 调通：纽约 3 天，三辆车各写每天价 |
| Wyndham | 调通：纽约三家温德姆酒店，每晚价与 3 晚总价 |
| Uber | 只限美国境内：维也纳的问法它不查；纽约 JFK 到时代广场调通，但价格只在卡片上，正文读不到数 |
| Expedia | 两次调用都回 “Unknown error”；目录注明目前只给美国旅客用 |

价格只在卡片上的（eDreams、Uber、Rome2Rio 的班次），AI 应用写不进回答、也记不成 `fare`，要用户自己看卡片。Tripadvisor 从服务器能连上，但 3 次搜索都超时。

**要登录或要 key 的（只列出，不推荐自动接）：** Turkish Airlines（要 Miles&Smiles 账号，只有土航航班）、Hertz（要登录）、Mapbox（OAuth 登录）、Google Maps Grounding Lite（要 Google Cloud 的 key，可能收费）、Vio（要合作方 key；普通用户用上面的 Vio 预填链接）。

**只有 ChatGPT 应用、没有可填的连接器地址的：** Skyscanner（只做机票）、Omio、Trainline、FlixBus、Vio、Booking.com、Expedia。在 ChatGPT 里从 Apps 加。Airbnb、Hostelworld、Kayak 没有官方连接器；网上的 Airbnb、Skyscanner、Omio 连接器是第三方抓取的，可能违反条款、随时失效，不推荐。

- 查询的起讫地、日期、人数会发给你连的那家，适用它的条款。
- 一个连接器连上了不等于会被用：2026-12-12 的 36 格重放里 trivago 一直连着、一次没被调；那 6 题都在问交通，没有一题问住宿价。

## 各运行环境能做什么

TripWright 服务本身只存计划、给链接、记下 AI 应用查到的价；它不调模型、不开浏览器、不查价。下表说的是“连着 TripWright 的那个 AI 应用”能做什么。“实测”是 2026-12-12、12-13 我们在一台 Mac 上逐家试的；“没核”是查不到、也没试。

| 运行环境 | 连 TripWright | 加别的连接器 | 开浏览器读页 | 能读 Skyscanner、Booking 结果页吗 | 价格从哪来 |
| --- | --- | --- | --- | --- | --- |
| Claude 网页（claude.ai） | 能（实测）：Plugins → Add custom connector；地址要公网 HTTPS、443 端口；Free 只能加 1 个自定义连接器 | 能：目录里一键加，不用登录（2026-12-13 实测：Booking.com、eDreams、Rome2Rio、Turo、Wyndham 调通；Uber 只限美国；Expedia 报错、只限美国旅客；见上一节） | 有网页搜索和读页；装了 Claude in Chrome 扩展时，实测它在用户 Chrome 里开过 FlixBus 与 Booking.com 页 | 用户自己的 Chrome 能读到价：2026-12-13 在一台家用 Mac 的 Chrome 里打开预填链接给的 Skyscanner（2 个）、Booking.com（2 个）、Vio、Omio、Google Flights 结果页，7/7 打开、读到价、0 次验证码（用浏览器自动化工具开的，不是经 Claude in Chrome） | 连接器；开了 Claude in Chrome 的也可读页；再加预填链接 |
| Claude 桌面应用 | 官方帮助写能加自定义连接器；没实测 | 能（同网页） | 设置里打开 Claude in Chrome 后能（官方帮助，要付费计划）；没实测 | 没核 | 连接器；开了 Claude in Chrome 的也可读页 |
| Claude Code 命令行 | 能（实测）：`claude mcp add --transport http tripwright <地址>`；本机跑，内网和 localhost 也能连 | 能，任何远程 MCP；但 Booking.com 文档写不支持 Claude Code，claude.ai 里加的连接器不会自动出现在这里（实测） | 不连 Chrome 时只有网页抓取，读不了靠脚本渲染的页 | 不能：服务器端抓取被验证码拦下（实测） | 自己加的连接器（上面“调通”的 8 家，含火车、大巴的 Virail、OUIGO）＋预填链接 |
| Claude Code 连 Chrome（`claude --chrome`） | 能（同上） | 能（同上） | 能：用你自己的 Chrome 和登录状态，遇到登录或验证码会停下等你（官方文档；要付费计划、用 `/login` 登录） | 用户自己的 Chrome 里 7/7 结果页读到价、0 次验证码（2026-12-13，同上一行）；经 `--chrome` 读价没实测 | 连接器＋自己读页（记成 `read_from="page"`）＋预填链接 |
| ChatGPT | 只在网页版加。官方帮助现写完整的自定义 MCP 给 Business、Enterprise、Edu；我们 2026-11-12 在 Free 上实测能加能用；Plus 没核（见 [deploy/CLIENTS.md](../deploy/CLIENTS.md#chatgpt)） | 能：Apps 里有 Booking.com、Expedia、Skyscanner、Omio、Trainline、FlixBus、trivago、Vio 等，按地区和计划有限制 | 付费计划有云端浏览器（在 OpenAI 的机器上跑，不用你的浏览器） | 没核；官方帮助写网站可能拦自动程序 | Apps；再加预填链接 |
| Devin | 能（实测）：网页 Customize → MCPs → Import JSON；命令行 `devin mcp add`。个人加的连接器会同步进你所有 Devin 会话 | 能 | 会话机器里有浏览器，验证码可由你接手 | 没核；它在云端机器上，推断会像服务器一样碰到验证码 | 连接器、会话浏览器；实测里主要靠网页搜索 |
| Gemini 网页 | 官方帮助写能加自定义应用，但限美国、英文界面、18 岁以上；实测中文界面里没有入口 | 目录应用（实测 8 个） | 没核 | 没核 | 没核 |
| Gemini 命令行 | 能加上（实测 `gemini mcp add`，显示 Connected）；实测时网页搜索一路一直限额报错，没走到 TripWright | 能 | 只有网页抓取与搜索，没有浏览器 | 不能（服务器端抓取，同 Claude Code 命令行） | 自己加的连接器＋预填链接 |
| 你自己用 Docker 部署的 TripWright | 它就是服务端。网页版应用（Claude 网页、ChatGPT）要它有公网 HTTPS 地址；本机命令行可以连内网或 localhost | 不适用：连接器加在 AI 应用里 | 不开浏览器 | 不读 | 自己不出价；价格只来自连它的 AI 应用 |

出处：Claude 自定义连接器 <https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp>；Claude in Chrome <https://support.claude.com/en/articles/12012173-get-started-with-claude-in-chrome>、<https://code.claude.com/docs/en/chrome>；Claude Code 连接 MCP <https://code.claude.com/docs/en/mcp>；ChatGPT 开发者模式 <https://help.openai.com/en/articles/12584461-developer-mode-and-full-mcp-connectors-in-chatgpt>、云端浏览器 <https://help.openai.com/en/articles/11752874-using-cloud-browser-in-chatgpt>；Devin <https://docs.devin.ai/work-with-devin/mcp>；Gemini 自定义应用 <https://support.google.com/gemini/answer/17209137?hl=en>；Gemini CLI <https://www.geminicli.com/docs/tools/mcp-server>；Booking.com 连接器 <https://developers.booking.com/mcp/booking-connector/about>。均 2026-12-12 读。

### 部署上做不到的事

- **服务自己不查价、不开网页。** 你自己用 Docker 部署了 TripWright，它也只存计划、给预填链接、记下 AI 应用查到的价；查价要靠你用的 AI 应用（它的连接器或浏览器），或你自己点开链接。
- **内网或 localhost 上的服务，网页版应用连不上。** Claude 网页、ChatGPT 从它们自己的机房来连，要公网 HTTPS 地址（Claude 还要 443 端口）；只有在你电脑上跑的命令行工具（Claude Code、Gemini CLI、Devin 命令行）能连内网地址。
- **服务器上的程序读不了 Skyscanner、Booking.com 的结果页。** 从服务器打开会碰到验证码或人机验证。用户自己电脑上的 Chrome 打开同样的页没有这个问题（2026-12-13 一台家用 Mac：7 个结果页 0 次验证码、都读到价），所以要用你自己浏览器的 AI 应用（Claude Code 连 Chrome、Claude 桌面或扩展里的 Claude in Chrome）去读；碰到验证码要你自己点。
- **不少官方连接器拦机房地址。** Booking.com、Expedia、eDreams、Rome2Rio 等，从我们的服务器握手就被拦。在 Claude 网页里加、由 Anthropic 去连，2026-12-13 实测能用（Expedia、Uber 除外，见“比价连接器”一节）；放在你自己服务器上的程序代你调，大概率不通。
- **有些应用不让所有人加自定义连接器。** ChatGPT 只能在网页版加，官方帮助写的计划与我们在 Free 上的实测不完全一致（见 [deploy/CLIENTS.md](../deploy/CLIENTS.md#chatgpt)）；Gemini 网页限美国、英文界面、18 岁以上。连不上 TripWright 的环境，只能用它们自带的应用查价。

## 天气与地名

**天气：** [Open-Meteo](https://open-meteo.com/) 提供温度、降雨概率、风速等预报，按 CC BY 4.0 署名；免费 API 的用途与限额见[服务条款](https://open-meteo.com/en/terms)。本实现给今天／明天的预报设 3 小时缓存有效期、后天 6 小时、更远日期 12 小时。这是本地刷新策略，不是天气在这些时段内必定不变；官方预警仍应看当地气象机构。

**地名：** Nominatim 使用 OpenStreetMap 数据，保留 © OpenStreetMap contributors 与 [ODbL 署名](https://www.openstreetmap.org/copyright)。公共接口要求识别用的 User-Agent、缓存与不超过每秒一次请求；本实现单实例串行并至少间隔一秒。多实例部署还需控制合计用量。详见 [Nominatim 使用政策](https://operations.osmfoundation.org/policies/nominatim/)。它用于地名解析，不是自动补全或批量抓取入口。`query(kind="weather")` 与 `query(kind="opening")` 传地名时先匹配本行程已存地点（编号、原名、别名及唯一短写，不撞行程地区名）；未命中或该地点尚无坐标时再经此处解析，当前行程有坐标时自动带 `viewbox` 偏向行程所在区域（不设 `bounded=1`）并按规范化地名与 `viewbox` 缓存；去重只合并同一个 OSM 对象（`osm_type` 与 `osm_id` 都相同；不带 OSM 号的替身只在坐标完全相同时合并），不按距离或行政层级猜测合并；若解析结果距本行程最近地点超过 300 公里，不当作确定结果，并在返回里标明所用地点、距离与候选坐标。

**网站排行程时的地名：** 托管站[替人排整趟行程](WEBSITE_PLANS.md)时，先问 komoot 的公共 [Photon](https://photon.komoot.io)（同样是 OpenStreetMap 数据，要求合理使用、用量大会被限速），没有才问 Nominatim；全站合计每秒最多一次，带可识别的 User-Agent，查到的存下来各趟共用。自己装的服务不用它。

**地名别名表：** `src/tripwright/place_aliases.yaml` 由 [GeoNames](https://www.geonames.org/) 的 cities500 数据生成，按 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) 使用；数据下载自 <https://download.geonames.org/export/dump/cities500.zip>，生成脚本是 `scripts/build_place_aliases.py`。改动：只保留全球人口 10 万以上、以及生成时指定地区（默认 `AT`）500 人以上且带中文别名的地点；每种拼法最多保留 8 条；去掉地区前缀与行政后缀、德文名的修饰语；剔除示例行程自己的地名（`example_trip.reserved_names()`）。生成结果随代码签入，运行时不联网、不建表。许可证全文见 <https://creativecommons.org/licenses/by/4.0/legalcode>。

**城市坐标表：** `src/tripwright/render/city_coords.tsv` 由 [OpenTravelData](https://github.com/opentraveldata/opentraveldata) 的 `opentraveldata/optd_por_public.csv` 按 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) 使用，生成脚本是 `scripts/build_city_coords.py`，数据 2026-12-12 下载。改动：只取机票地名表里的城市代码各自的城市点（location type C、现行代码），经纬度保留 3 位小数。用途只有一处：途中过夜那一晚的 trivago 调用填上城市中心。生成结果随代码签入，运行时不联网。

**机票地名表：** `src/tripwright/render/flight_places.tsv` 由 [OpenTravelData](https://github.com/opentraveldata/opentraveldata) 的 `opentraveldata/optd_por_public.csv` 按 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) 使用，加上 [OurAirports](https://ourairports.com/data/) 的 `airports.csv`（<https://davidmegginson.github.io/ourairports-data/airports.csv>，公有领域）判断哪些机场有定期航班；生成脚本是 `scripts/build_flight_places.py`，两份数据 2026-12-12 下载。改动：只保留有定期航班的大中型机场及它们所属的 IATA 城市代码；筛选并裁剪了代码、名字与 page rank（城市最多 12 个拉丁字母名、机场最多 6 个，另加中文名；page rank 保留 4 位小数）；中文名转出简体（OpenCC t2s），一个中文名只留给 page rank 最高的那座城市。表里的中文名还并入了本仓 GeoNames（CC BY 4.0）的 `place_aliases.yaml` 与 `render/ground_cities.yaml`、`recall.yaml` 里的城市名，只按条目的键名（地方本身的名字）对上，不按别名撞名。生成结果随代码签入，运行时不联网、不建表。

## 额外实时来源

Transitous 没有某地区的数据或没有实时时，部署可以自己跑一个 MOTIS，喂这个地区的 GTFS 与 GTFS-RT，用 `TRIPWRIGHT_TRANSIT_SOURCES` 指过去；两端都在它范围里的查询走它，其余照旧走 Transitous。做法见 [transit-sources.zh-CN.md](transit-sources.zh-CN.md)。做计划时，没接实时源的地区会被点名问一次要不要配，附上这份做法。

Wiener Linien 与 VAO 自己的接口不是 GTFS-RT，MOTIS 读不了；当前没有对应适配器，也没有设置页可粘贴密钥。服务可以询问并记录用户对来源的选择，但记录选择不等于已完成连接。

- **Wiener Linien：** 可作为维也纳的额外实时来源候选；本项目目前不提供“说要就开”的功能，接入前再核接口、覆盖与条款。
- **VAO：** 如需接入，由用户本人向服务商确认合同、资格、接口和申请凭据；agent 不代用户签约。当前未验证它在本项目中的实时覆盖、请求额度或开通时长，不作承诺。
- **其他地区：** 有公开 GTFS-RT 的，照上面的做法自己接；不能据此宣称已有全球实时数据。

Google 数据 API 和非官方 HAFAS 接口当前没有接入。回答中的 Google 地图导航链接只是链接，不表示调用了 Google 的数据接口。

## 署名

- [Transitous 数据来源](https://transitous.org/sources/)。
- [© OpenStreetMap contributors](https://www.openstreetmap.org/copyright)，用于交通与地名数据。
- [Open-Meteo](https://open-meteo.com/)，天气数据 CC BY 4.0。
- [GeoNames](https://www.geonames.org/)，地名别名表（`cities500.zip`）与欧洲地面交通城市表清单（`cities15000.zip`），CC BY 4.0（见上文“地名别名表”与 `render/ground_cities.yaml`）；机票地名表的中文名也并入了它（见上文“机票地名表”）。
- [OpenTravelData](https://github.com/opentraveldata/opentraveldata)，机票地名表的城市与机场代码、名字和 page rank，城市坐标表的城市点，[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)；筛选并裁剪了代码、名字与 page rank，城市点只取机票地名表里的城市、保留 3 位小数（见上文“机票地名表”“城市坐标表”）。
- [OurAirports](https://ourairports.com/data/)，哪些机场有定期航班，公有领域（Public Domain）。
- [tzfpy](https://github.com/ringsaturn/tzfpy)（MIT 代码许可；内嵌来自 [timezone-boundary-builder](https://github.com/evansiroky/timezone-boundary-builder) / `tzf-dist` 的简化时区边界数据，边界取自 © OpenStreetMap contributors，[ODbL 1.0](https://opendatacommons.org/licenses/odbl/1-0/)），在 `query(kind="transit")` 缺少时区时按起点经纬度离线查 IANA 时区并与上游站点 `tz` 互核（不一致时以坐标为准）。

额外来源接入后，再按其实际条款补充署名与使用边界。
