# Use your own TripWright from a WeChat mini program

[中文](WECHAT.zh-CN.md)

The mini program is in [`apps/weapp-shell`](../apps/weapp-shell). It signs people in with WeChat, shows their trips, adds a plan to a day or records a request, and connects to a website account.

**You can try it on your own computer today. Before other people can use it, two filings with the Chinese authorities are needed: one for the mini program, one for the server's domain.** WeChat Cloud Hosting replaces the second one, but that route needs more code.

WeChat's rules below were read on its official pages on 2026-12-23; the sources are at the end. Rules change, so open them again before you start.

## Open it on your own computer

You need [WeChat DevTools](https://developers.weixin.qq.com/miniprogram/dev/devtools/download) and a [test account](https://developers.weixin.qq.com/miniprogram/dev/devtools/sandbox.html). You get a test account by scanning a code in WeChat, without registering a mini program. Its page shows an AppID and an AppSecret.

1. Start the site as in [deploy/ACCOUNTS.md](../deploy/ACCOUNTS.md), with two more settings:

   | Variable | Value |
   | --- | --- |
   | `TRIPWRIGHT_WECHAT_APP_ID` | The AppID. |
   | `TRIPWRIGHT_WECHAT_APP_SECRET` | The AppSecret, or its file path in `TRIPWRIGHT_WECHAT_APP_SECRET_FILE`. It stays on the server and never goes into the mini program. |

2. Build the mini program:

   ```bash
   cd apps/weapp-shell
   pnpm install
   WEAPP_APPID=<AppID> VITE_API_BASE=http://127.0.0.1:<port> pnpm run build
   ```

3. Import `apps/weapp-shell/dist` in DevTools. In the project's local settings, turn on the option that skips the check of request domains.

It also builds without `WEAPP_APPID` and `VITE_API_BASE`. The pages then open and say that there is no server address.

## Before other people can use it

| What | Where | Note |
| --- | --- | --- |
| Register a mini program | [mp.weixin.qq.com](https://mp.weixin.qq.com) | A personal account needs an adult with Chinese identity information and a verified WeChat account. A company can prove itself through WeChat verification, which costs CNY 300. |
| Choose a service category | Mini program console | Of the categories open to individuals, “工具 → 备忘录” (tools, memo) is the closest. Only the review tells whether it is accepted. |
| File the mini program (小程序备案) | “去备案” on the console's home page | Five steps: the form, WeChat's check (1–2 working days), an SMS check, the provincial authority's review, done. An individual needs a Chinese ID card. |
| Get the AppID and AppSecret | Console, “管理 → 开发管理” | If the API IP allowlist is on, add your server's outgoing address, or sign-in fails. |
| Write the privacy guide | Console, “设置 → 服务内容声明” | Declare the clipboard. Copying a trip's main points uses `wx.setClipboardData`, and WeChat disables it when it is not declared. |
| Let the mini program reach your server | Next section | Most of the time and money goes here. |

**One more rule if your server uses a model to change trips.** WeChat has a separate category for AI-generated content (深度合成). It asks for an algorithm filing and, for someone else's model, an agreement with that company. It is listed for non-personal accounts; we did not find it in the list for individuals. The mini program does not call a model today: it stores what people write.

## Reaching your server: two routes

A mini program may only call domains registered in advance. They must use https and have an ICP filing. WeChat Cloud Hosting needs no registered domain.

### Route 1: an ICP filing for your domain

- **How:** rent a server from a cloud provider in mainland China, which submits the filing for you. Once it is approved, add `https://<your-domain>` under “开发 → 开发设置 → 服务器域名” as a request domain. Then build the mini program with that address. No code changes.
- **Cost:** a server in mainland China. Tencent Cloud, for example, asks for a prepaid one of at least 3 months. The provincial authority reviews the filing, so the date is not in your hands.
- **For:** people who plan to run the service in mainland China anyway.

### Route 2: WeChat Cloud Hosting

- **How:** the mini program sends requests with `wx.cloud.callContainer`, and WeChat passes them to your container on Cloud Hosting.
- **Code to write:** the mini program uses `wx.request` today. The one call in `src/utils/api.ts` has to change.
- **Do not put TripWright itself there.** The containers do not keep files: a restart or a change of scale loses what was written, and TripWright keeps accounts and trips as files. What can work is a small forwarder on Cloud Hosting that passes requests to your existing server. We have not tried this.
- **Limits:** a request waits 15 seconds at most, sends up to 100 KiB and receives up to 1000 KiB. The only region is Shanghai.
- **Cost:** the first environment has a free allowance for 3 months, then you pay for use. The smallest size (0.25 core, 0.5 GB) costs CNY 0.02975 an hour, about CNY 22 for a month without a pause. Traffic to your server costs CNY 0.8 per GB on top. Scaling to zero is cheaper, but the service stops after half an hour without use and the next request fails.
- **For:** people whose server is outside mainland China and should stay there.

**Which one:** with a server in mainland China, take route 1. With a server elsewhere, try route 2 first, then decide whether to move. Neither route removes the mini program's own filing.

## Sources

All in Chinese.

- Domains need an ICP filing, Cloud Hosting is the exception: [network](https://developers.weixin.qq.com/miniprogram/dev/framework/ability/network.html)
- Registration and verification: [getting started](https://developers.weixin.qq.com/miniprogram/introduction/); categories: [open categories](https://developers.weixin.qq.com/minigame/product/material/)
- Filing a mini program: [guide](https://developers.weixin.qq.com/minigame/product/record/record_guidelines.html)
- AppSecret: [view and reset](https://developers.weixin.qq.com/doc/oplatform/developers/dev/appid.html); IP allowlist: [mini programs](https://developers.weixin.qq.com/doc/oplatform/developers/product/miniprogram/)
- The clipboard has to be declared: [privacy guide](https://developers.weixin.qq.com/miniprogram/dev/framework/user-privacy/miniprogram-intro.html)
- Cloud Hosting: [calls from a mini program](https://developers.weixin.qq.com/minigame/dev/wxcloudrun/src/development/call/mini.html), [prices](https://developers.weixin.qq.com/miniprogram/dev/wxcloudservice/wxcloudrun/src/Billing/price.html), [containers keep no files](https://developers.weixin.qq.com/minigame/dev/wxcloudrun/src/guide/service/faq.html), [region](https://developers.weixin.qq.com/minigame/dev/wxcloudrun/src/guide/env/envsetting.html)
- What a filing asks of the server: [Tencent Cloud](https://cloud.tencent.com/document/product/243/19628)
