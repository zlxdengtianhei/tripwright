# 让微信小程序用上你自己的 TripWright

[English](WECHAT.md)

小程序在 [`apps/weapp-shell`](../apps/weapp-shell)。它用微信登录，能看自己的行程，能给某一天加一条安排、记一条要求，也能接上网站账号。

**在自己电脑上试，今天就可以。给别人用要先过两道备案：小程序本身一道，服务器域名一道。** 服务器域名那一道可以改走微信云托管，但那条路要另写代码。

下面写到微信规则的地方，都是 2026-12-23 从微信官方页面读到的，出处列在最后。规则会变，办之前再打开看一眼。

## 先在自己电脑上打开

要准备：[微信开发者工具](https://developers.weixin.qq.com/miniprogram/dev/devtools/download)，和一个[测试号](https://developers.weixin.qq.com/miniprogram/dev/devtools/sandbox.html)（微信扫码就能领，不用注册小程序）。测试号的管理页上有它的 AppID 和 AppSecret。

1. 照 [deploy/ACCOUNTS.md](../deploy/ACCOUNTS.md) 启动网站，另外加上这两项：

   | 变量 | 值 |
   | --- | --- |
   | `TRIPWRIGHT_WECHAT_APP_ID` | AppID |
   | `TRIPWRIGHT_WECHAT_APP_SECRET` | AppSecret。也可以写进文件，用 `TRIPWRIGHT_WECHAT_APP_SECRET_FILE` 给出路径。它只放在服务器上，不放进小程序。 |

2. 构建小程序：

   ```bash
   cd apps/weapp-shell
   pnpm install
   WEAPP_APPID=<AppID> VITE_API_BASE=http://127.0.0.1:<端口> pnpm run build
   ```

3. 在开发者工具里导入 `apps/weapp-shell/dist`，到“详情 → 本地设置”勾选不校验请求域名那一项。

不填 `WEAPP_APPID` 和 `VITE_API_BASE` 也能构建，页面能打开，但会写明没有服务器地址。

## 给别人用之前，要办的事

| 要办的事 | 在哪办 | 要注意什么 |
| --- | --- | --- |
| 注册小程序 | [mp.weixin.qq.com](https://mp.weixin.qq.com) | 个人账号要年满 18 岁、有国内身份信息、微信已实名。企业可以用微信认证来验证主体，费用 300 元。 |
| 选服务类目 | 小程序后台 | 开放给个人的类目里，和这个小程序最接近的是“工具 → 备忘录”。审核认不认，要提交了才知道。 |
| 小程序备案 | 小程序后台首页的“去备案” | 五步：填信息、平台初审（1—2 个工作日）、短信核验、省通信管理局审核、完成。个人要身份证。 |
| 取 AppID 和 AppSecret | 小程序后台“管理 → 开发管理” | 开了 API IP 白名单的，把服务器的出口 IP 加进去，否则登录会失败。 |
| 写用户隐私保护指引 | 小程序后台“设置 → 服务内容声明” | 要声明“读取你的剪切板”。复制行程要点用的是 `wx.setClipboardData`，不声明，这个功能会被微信禁用。 |
| 让小程序连得到服务器 | 见下一节 | 费时费钱的主要是这一步。 |

**如果你的服务器会用模型替人改行程，再多看一条。** 微信把 AI 生成内容单列为“深度合成”类目，要交算法备案，用别家模型的还要交与对方的合作协议。这个类目列在非个人账号下，我们在个人账号的清单里没有找到。现在的小程序不调用模型：写什么就存什么。

## 让小程序连得到服务器：两条路

微信规定，小程序只能请求事先登记的域名，域名必须是 https，而且必须经过 ICP 备案。用微信云托管的不用登记域名。

### 路一：给域名做 ICP 备案

- **做法：** 在中国内地的云服务商那里买服务器，由它替你提交备案；通过以后，到小程序后台“开发 → 开发设置 → 服务器域名”，把 `https://<你的域名>` 填进 request 合法域名。然后用这个地址重新构建小程序。代码不用改。
- **代价：** 要有内地服务器。以腾讯云为例，要包年包月、至少买 3 个月。备案由省通信管理局审，时间不由你定。
- **适合：** 本来就打算把服务放在内地的人。

### 路二：用微信云托管

- **做法：** 小程序改用 `wx.cloud.callContainer` 发请求，微信在内部把请求送到你放在云托管上的容器。
- **要另写的代码：** 小程序现在用的是 `wx.request`，要换掉 `src/utils/api.ts` 里的那一处。
- **不能把 TripWright 直接放上去。** 云托管的容器不保存文件，重启或扩缩容以后，写进去的都会没有，而 TripWright 把账号和行程存成文件。可行的放法是只在云托管上放一个转发，把请求转给你现有的服务器。这个放法我们没有试过。
- **限制：** 一次请求最多等 15 秒，发出不超过 100 KiB，收回不超过 1000 KiB。机房目前只在上海。
- **代价：** 第一个环境有 3 个月免费额度，之后按用量付费。最小的规格（0.25 核、0.5 GB）每小时 0.02975 元，整月不停约 22 元，转发到外面的流量另算，每 GB 0.8 元。允许缩到 0 个实例会更省，但半小时没人用就会停，停了以后的第一次请求会报错。
- **适合：** 服务器在境外、又不想搬的人。

**怎么选：** 服务器在内地，走路一。服务器在境外，先走路二做一次试验，再决定要不要搬。两条路都免不了小程序自己的那道备案。

## 出处

- 域名必须 ICP 备案、云托管例外：[网络](https://developers.weixin.qq.com/miniprogram/dev/framework/ability/network.html)
- 注册与认证：[小程序接入指南](https://developers.weixin.qq.com/miniprogram/introduction/)；类目：[开放的服务类目](https://developers.weixin.qq.com/minigame/product/material/)
- 小程序备案：[操作指引](https://developers.weixin.qq.com/minigame/product/record/record_guidelines.html)
- AppSecret：[如何查看和重置](https://developers.weixin.qq.com/doc/oplatform/developers/dev/appid.html)；IP 白名单：[小程序与小游戏](https://developers.weixin.qq.com/doc/oplatform/developers/product/miniprogram/)
- 剪切板要声明：[隐私保护指引内容介绍](https://developers.weixin.qq.com/miniprogram/dev/framework/user-privacy/miniprogram-intro.html)
- 云托管：[小程序访问](https://developers.weixin.qq.com/minigame/dev/wxcloudrun/src/development/call/mini.html)、[价格](https://developers.weixin.qq.com/miniprogram/dev/wxcloudservice/wxcloudrun/src/Billing/price.html)、[容器不保存文件](https://developers.weixin.qq.com/minigame/dev/wxcloudrun/src/guide/service/faq.html)、[地域](https://developers.weixin.qq.com/minigame/dev/wxcloudrun/src/guide/env/envsetting.html)
- 备案对服务器的要求：[腾讯云](https://cloud.tencent.com/document/product/243/19628)
