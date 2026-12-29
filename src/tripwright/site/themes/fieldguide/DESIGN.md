---
version: alpha
name: TripWright·明快导览卡（D4）
description: TripWright 正式站托管页面与分享页的 D4「明快导览卡 · Modular Fieldguide」取值表。无框雾灰分层、松青主色、十二色与六级字号；分享页沿用的旧键名全部映射到同一组 D4 值，不新增界面色。
colors:
  ground: "#ffffff"
  surface: "#f3f5f7"
  surface-active: "#e6f3f1"
  rule: "#dde3ea"
  ink: "#16202a"
  ink-2: "#526170"
  muted: "#708090"
  accent: "#0f766e"
  accent-hover: "#0b5e58"
  warn: "#b45309"
  warn-bg: "#fef3c7"
  ok: "#15803d"
  paper: "#ffffff"
  water: "#e6f3f1"
  line: "#dde3ea"
  pin: "#0f766e"
  struck: "#b45309"
  added: "#fef3c7"
typography:
  caption:
    fontFamily: system-ui, -apple-system, "PingFang SC", "Hiragino Sans GB", "Noto Sans CJK SC", "Microsoft YaHei", sans-serif
    fontSize: 12px
    fontWeight: 400
    lineHeight: 1.4
    fontFeature: '"tnum"'
  label:
    fontFamily: system-ui, -apple-system, "PingFang SC", "Hiragino Sans GB", "Noto Sans CJK SC", "Microsoft YaHei", sans-serif
    fontSize: 13px
    fontWeight: 500
    lineHeight: 1.4
    fontFeature: '"tnum"'
  figure:
    fontFamily: system-ui, -apple-system, "PingFang SC", "Hiragino Sans GB", "Noto Sans CJK SC", "Microsoft YaHei", sans-serif
    fontSize: 13px
    fontWeight: 700
    lineHeight: 1
    fontFeature: '"tnum"'
  control:
    fontFamily: system-ui, -apple-system, "PingFang SC", "Hiragino Sans GB", "Noto Sans CJK SC", "Microsoft YaHei", sans-serif
    fontSize: 14px
    fontWeight: 500
    lineHeight: 1.4
    fontFeature: '"tnum"'
  body:
    fontFamily: system-ui, -apple-system, "PingFang SC", "Hiragino Sans GB", "Noto Sans CJK SC", "Microsoft YaHei", sans-serif
    fontSize: 16px
    fontWeight: 400
    lineHeight: 1.55
    fontFeature: '"tnum"'
  body-day:
    fontFamily: system-ui, -apple-system, "PingFang SC", "Hiragino Sans GB", "Noto Sans CJK SC", "Microsoft YaHei", sans-serif
    fontSize: 16px
    fontWeight: 400
    lineHeight: 1.55
    fontFeature: '"tnum"'
  stop-title:
    fontFamily: system-ui, -apple-system, "PingFang SC", "Hiragino Sans GB", "Noto Sans CJK SC", "Microsoft YaHei", sans-serif
    fontSize: 16px
    fontWeight: 700
    lineHeight: 1.35
    fontFeature: '"tnum"'
  heading-3:
    fontFamily: system-ui, -apple-system, "PingFang SC", "Hiragino Sans GB", "Noto Sans CJK SC", "Microsoft YaHei", sans-serif
    fontSize: 16px
    fontWeight: 700
    lineHeight: 1.35
  heading-2:
    fontFamily: system-ui, -apple-system, "PingFang SC", "Hiragino Sans GB", "Noto Sans CJK SC", "Microsoft YaHei", sans-serif
    fontSize: 18px
    fontWeight: 700
    lineHeight: 1.35
  heading-1:
    fontFamily: system-ui, -apple-system, "PingFang SC", "Hiragino Sans GB", "Noto Sans CJK SC", "Microsoft YaHei", sans-serif
    fontSize: 24px
    fontWeight: 700
    lineHeight: 1.3
  time:
    fontFamily: system-ui, -apple-system, "PingFang SC", "Hiragino Sans GB", "Noto Sans CJK SC", "Microsoft YaHei", sans-serif
    fontSize: 16px
    fontWeight: 700
    lineHeight: 1.35
    fontFeature: '"tnum"'
rounded:
  none: 0px
  control: 4px
  panel: 6px
  pin: 50%
spacing:
  step-1: 4px
  step-2: 8px
  step-3: 12px
  step-4: 16px
  step-5: 20px
  step-6: 24px
  step-7: 32px
  step-8: 48px
shadow: 0 1px 2px rgba(22, 32, 42, 0.06)
components:
  page:
    backgroundColor: "{colors.ground}"
    textColor: "{colors.ink}"
    typography: "{typography.body}"
  topbar:
    backgroundColor: "{colors.ground}"
    textColor: "{colors.ink}"
  segment:
    backgroundColor: "{colors.surface}"
    rounded: "{rounded.panel}"
    padding: 4px
  segment-active:
    backgroundColor: "{colors.ground}"
    textColor: "{colors.accent}"
    rounded: "{rounded.control}"
  stop-row:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    rounded: "{rounded.panel}"
  stop-row-selected:
    backgroundColor: "{colors.ground}"
    textColor: "{colors.ink}"
    rounded: "{rounded.panel}"
  pin-booked:
    backgroundColor: "{colors.accent}"
    textColor: "{colors.ground}"
    typography: "{typography.figure}"
  pin-visit:
    backgroundColor: "{colors.ground}"
    textColor: "{colors.accent}"
    typography: "{typography.figure}"
  pin-meal:
    backgroundColor: "{colors.ground}"
    textColor: "{colors.ink-2}"
    rounded: "{rounded.panel}"
    typography: "{typography.figure}"
  button-primary:
    backgroundColor: "{colors.accent}"
    textColor: "{colors.ground}"
    rounded: "{rounded.panel}"
  button-secondary:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    rounded: "{rounded.panel}"
  alert-pending:
    backgroundColor: "{colors.warn-bg}"
    textColor: "{colors.warn}"
    rounded: "{rounded.panel}"
  preview-diff:
    backgroundColor: "{colors.surface-active}"
    textColor: "{colors.ink}"
    rounded: "{rounded.panel}"
---

# TripWright·明快导览卡（D4 · Fieldguide）

**范围：** Trip 正式站（`https://trip.guiming.net`）托管页面与按此主题渲染的分享页。定稿正本是
`context-infra/adhoc_jobs/design_directions_20261229-1103/deliverables/DESIGN_trip_d4.md`（12-29 D4 方向）。
本文件只登记程序读取的取值表；页面的构件与版式写在 `platform/pages/site.css` 与本目录 `theme.css`。

## 取值

- **颜色 12 个：** `--ground:#ffffff`、`--surface:#f3f5f7`、`--surface-active:#e6f3f1`、`--rule:#dde3ea`、
  `--ink:#16202a`、`--ink-2:#526170`、`--muted:#708090`、`--accent:#0f766e`、`--accent-hover:#0b5e58`、
  `--warn:#b45309`、`--warn-bg:#fef3c7`、`--ok:#15803d`。旧的分享页键名（`paper/water/line/pin/struck/added`）
  全部映射到同一组值，不引入第十三个界面色。
- **字号 6 级：** 12 / 13 / 14 / 16 / 18 / 24px；全程 `font-variant-numeric: tabular-nums`。
  单页明示例外只有 `.hero h1`（28px）与 `.door .code`（36px），留在站点样式表里，不进这张共享表。
- **圆角：** `0`、`4px`（control）、`6px`（panel）；圆钉与圆点 `50%`（`pin` 键，语义正圆）。
- **间距 8 级：** 4 / 8 / 12 / 16 / 20 / 24 / 32 / 48px。
- **阴影 1 档：** `--shadow: 0 1px 2px rgba(22, 32, 42, 0.06)`，只用于顶栏、地图浮层、当前选中站与吸底分割。
- **不做：** 渐变、毛玻璃、重投影、大于 6px 的常规圆角，以及表外颜色、字号或间距。

## 状态双编码

固定时间＝松青实心圆钉（`pin`）；灵活参观＝白底松青空心圆钉（`pin visit`）；餐饮＝白底次墨方钉（`pin meal`，6px）；
待核＝暖琥珀底加文字（`.pending-check` / `.alert`）；已核与满足＝林绿（`--ok`）。
修改前后对照：`del.tw-rev-old` 用 `--ink-2` 字与 `2px` `--warn` 删除线，`ins.tw-rev-new` 用 `--surface-active`
底与 `2px` `--accent` 下划线。
