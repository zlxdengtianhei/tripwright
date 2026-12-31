# Run a site where people sign in

`python -m tripwright.platform.cloud_server` serves one website and one `/mcp` address for many people. Each person signs in with GitHub, Google or a code sent to their email address, and sees only their own trips. AI apps get access through a browser sign-in; nobody copies a key. For a personal service with one secret address, use [SETUP.md](SETUP.md) instead.

## Settings

| Variable | Value |
| --- | --- |
| `TRIPWRIGHT_UNIFIED_WORKSPACE` | `1`: accounts, trips and the seven tools behind sign-in. |
| `TRIPWRIGHT_PUBLIC_ORIGIN` | The address people open, for example `https://trip.example.com`. It decides the callback addresses, the token audience and whether cookies are `Secure`, so it must be the public `https://` address even when a tunnel or proxy forwards plain HTTP. Changing it later disconnects every AI app. |
| `TRIPWRIGHT_DATA_DIR` | A persistent directory. It holds the signing key, accounts, app connections and trips; losing it signs everyone out and loses their trips. |
| `TRIPWRIGHT_GITHUB_CLIENT_ID`, `TRIPWRIGHT_GITHUB_CLIENT_SECRET` | From a GitHub OAuth App with callback `<origin>/auth/oauth/github/callback`. |
| `TRIPWRIGHT_GOOGLE_CLIENT_ID`, `TRIPWRIGHT_GOOGLE_CLIENT_SECRET` | From a Google OAuth web client with redirect URI `<origin>/auth/oauth/google/callback`. |
| `TRIPWRIGHT_SMTP_HOST`, `TRIPWRIGHT_SMTP_PORT`, `TRIPWRIGHT_SMTP_USERNAME`, `TRIPWRIGHT_SMTP_PASSWORD`, `TRIPWRIGHT_EMAIL_FROM` | Optional. The mail server that sends the sign-in codes, and the address they come from, for example `TripWright <code@mail.example.com>`. The port is `587` when not set. See [Sign in by email](#sign-in-by-email). |
| `TRIPWRIGHT_EMAIL_ADDRESS_HOUR`, `TRIPWRIGHT_EMAIL_NETWORK_HOUR`, `TRIPWRIGHT_EMAIL_SITE_DAY` | Optional limits on those emails: `3` an hour to one address, `10` an hour asked for from one network, `40` in 24 hours for the whole site. |
| `TRIPWRIGHT_CONTACT_EMAIL` | Optional. Where people can write to you; the privacy page shows it. Without it, that page points to this project's GitHub issues. |
| `TRIPWRIGHT_AI_APP_ACCOUNTS` | Optional. The only accounts that may connect an AI app, separated by commas, each as `provider:id`: `github:1234567` (`gh api users/<name> --jq .id` prints the number), or `email:nora@example.com` as their account page shows it. Without it, every signed-in account may. Set but empty, nobody may. The website is not affected. An account taken off the list loses the apps it connected at once, after a restart. |
| `TRIPWRIGHT_TG_BOT_TOKEN` | Optional. The token @BotFather gave for your bot; it opens the site inside Telegram. |
| `TRIPWRIGHT_WECHAT_APP_ID`, `TRIPWRIGHT_WECHAT_APP_SECRET` | Optional. From your WeChat mini program or test account; people then sign in from the mini program. See [docs/WECHAT.md](../docs/WECHAT.md). |
| `TRIPWRIGHT_ANTHROPIC_API_KEY` | Optional. An Anthropic API key; people can then change a trip on its page by writing one sentence. See [docs/WEBSITE_CHANGES.md](../docs/WEBSITE_CHANGES.md). |
| `TRIPWRIGHT_VERTEX_API_KEY`, `TRIPWRIGHT_GCP_PROJECT` | Optional. A Google Cloud API key for Vertex AI and the project it belongs to; people can then upload guides, which Gemini reads, and without an Anthropic key Gemini also changes trips from one sentence. See [docs/WEBSITE_GUIDES.md](../docs/WEBSITE_GUIDES.md) for the limits and the switch. The site then also plans whole trips; `TRIPWRIGHT_PLANNER=0` switches that off. See [docs/WEBSITE_PLANS.md](../docs/WEBSITE_PLANS.md). |
| `TRIPWRIGHT_FREE_PLANS`, `TRIPWRIGHT_FREE_CHANGES`, `TRIPWRIGHT_FREE_PLANS_BROWSER`, `TRIPWRIGHT_FREE_PLANS_NETWORK` | Optional limits while the site plans trips: `1` plan and `5` changes from one sentence for an account, `2` plans from one browser in 30 days, `5` from one network in 24 hours. |
| `TRIPWRIGHT_UNLIMITED_ACCOUNTS` | Optional. Accounts that the free uses and the daily model limits below do not apply to, written like `TRIPWRIGHT_AI_APP_ACCOUNTS`. Put your own here. |
| `TRIPWRIGHT_MODEL_DAILY_USD`, `TRIPWRIGHT_MODEL_DAILY_ASKS` | Optional limits on both keys together: `2` US dollars a day for the whole site; and `15` sentences a day for one person. Set a limit at each vendor too. |

The image built from `deploy/Dockerfile.cloud` contains the interactive trip view that `/app/` and the Telegram button open. Without the image, build `apps/web-shell` (`pnpm install && pnpm run build`) and set `TRIPWRIGHT_WEB_SHELL_DIST` to its `dist` directory; otherwise `/app/` answers 404 and nobody can sign in from Telegram.

[`site/compose.yaml`](site/compose.yaml) runs that image behind a Cloudflare Tunnel. The comments at its top say how to prepare its directory.

Every value can come from a file instead: append `_FILE` to the name and give the path. A sign-in button appears only when both of its values are set; one without the other stops the start.

Do not set `TRIPWRIGHT_SITE_PASSCODE` on this site. The passcode page stands in front of `/mcp` and `/oauth/*` too, and an AI app cannot fill it in.

## Before you open it to others

- **Back up every night, encrypted, to another machine.** The site does not do this itself, and its privacy page (`/privacy`) tells people that it happens. [Nightly backup](#nightly-backup) below sets it up in four steps; the last one, restoring once, shows that it works.
- **Read `/privacy` as your own statement.** It describes this software and the site at trip.guiming.net. Change what differs on yours in `src/tripwright/platform/pages/text.py`, such as how long backups are kept and how people reach you.

## Sign in by email

With a mail server set, the sign-in page has a field for an email address. The site sends a 6-digit code to it; the code works once, for 10 minutes, in the browser that asked, and ends after 5 wrong tries. An address that is new here gets a new account. Without `TRIPWRIGHT_SMTP_HOST` the field is not there.

- **Port.** `465` and `2465` use TLS from the start, every other port STARTTLS. The site signs in to the mail server only over TLS. Many hosting companies block outgoing `25`, `465` and `587`; take `2465` or `2587` there if the mail service has them.
- **Sender.** Its domain needs the SPF, DKIM and DMARC records that your mail service names, or the codes land in spam.
- **Limits.** They are counted in `identities.sqlite`, so a restart does not reset them. Keep the daily one below the quota of your mail service.
- **Bounces.** The site does not write to a domain that is not in the DNS, but it cannot see an email come back. Watch the bounce rate on the page of your mail service: many of them stop an account that has too many.
- **Temporary addresses** are refused by the list in `src/tripwright/platform/disposable_domains.txt`. Its first lines say where it comes from.
- **When emails fail** the log says `an email was not sent:` with the kind and the server's number, for example `SMTPAuthenticationError 535`. The other ways to sign in go on working.
- **To turn it off**, take out `TRIPWRIGHT_SMTP_HOST` and restart; the other lines may stay. People who have no other way to sign in are then locked out until it is back.

`/privacy` says that a service sends these emails for you, without its name. If you have to name it, add it to `privacy.account.note` in `src/tripwright/platform/pages/text.py`.

## Connect an AI app

Give the app `<origin>/mcp` and choose OAuth if it asks. The app opens a browser, the person signs in and allows it, and the app keeps the connection until 30 days pass without use. Someone who has no trip yet can start in the AI app; the first saved plan then appears on the website.

The app is identified by its published client document (Claude and ChatGPT do this) or by dynamic registration. The server must be able to reach `claude.ai` and `chatgpt.com` over HTTPS to read those documents. An app token opens trips only; it cannot link sign-ins or merge accounts.

To test on your own computer without GitHub or Google, set `TRIPWRIGHT_ENABLE_LOCAL_TEST_AUTH=1` with a `http://127.0.0.1:<port>` origin. The server refuses this setting on any other address.

## Open the site in Telegram

Create a bot with @BotFather, set `TRIPWRIGHT_TG_BOT_TOKEN`, start the site on its public address, then run once in the same environment:

```bash
python -m tripwright.platform.telegram_setup --dry-run   # what it will set
python -m tripwright.platform.telegram_setup             # set it; run again after a change of address or token
```

This sets the menu button, the descriptions and commands in English and Chinese, and the address Telegram sends messages to. Someone who opens the bot is signed in by Telegram's signature and sees the same pages as on the website. The bot answers every message with a button to open them; it does not chat and keeps no messages.

A person who already uses the website joins the two under **your name at the top → Add another way to sign in → Add Telegram**: the website shows a code, Telegram enters it, and the website asks whether that was them. Neither side alone can join the accounts. The WeChat mini program is joined the same way.

## Ending an AI app's access

A person sees the apps they connected on their account page (their name at the top) under **Connected AI apps**. **Disconnect** ends the app's access and refresh tokens at once, on every device where it is connected to that account; signing out of the website does not. An app can also end its own connection at `/oauth/revoke` (RFC 7009).

Connections are part of `identities.sqlite`. Restoring an older copy brings back apps that were disconnected after it was made, so tell people to check the list, or empty the table `oauth_refresh_tokens` so that every app has to ask again.

## Deleting a trip or an account

A person deletes a trip at the bottom of its page, and the account at the bottom of their account page. Both ask first; the account also asks to type a sentence. Only the website session can do it: an AI app's token is refused, and there is no tool for it.

The rows are removed from every database file, and their text is overwritten in the file and in its write-ahead log. The first commit takes the trip or the sign-ins away and notes what else has to go (`erased_trips` in `trips_index.sqlite`, `auth_erased_users` in `identities.sqlite`); the note is struck when everything is gone. If the server stops in between, the next start completes the deletion before it answers anyone. The log line `a deletion is not complete yet` means that a step failed; it is tried again at the next deletion and the next start. Rows left in those two tables after a start mean that it still fails.

Restoring an older backup brings deleted trips and accounts back. After a restore, delete them again. An account that is deleted and signed in to again starts a new daily allowance for the model; the site's own daily limit still holds.

## Nightly backup

[`site/backup.sh`](site/backup.sh) copies every database while the site runs, checks each copy, and stores them encrypted with [restic](https://restic.net) on another machine. Run it as root on the server; it needs `sqlite3` and `restic`.

1. Put the settings in `/etc/tripwright-backup.env`, readable by root only. `RESTIC_REPOSITORY` is a place on another machine, over SFTP or in a bucket ([formats and their credentials](https://restic.readthedocs.io/en/stable/030_preparing_a_new_repo.html)). Keep the password somewhere else too: without it the backups cannot be opened.

   ```sh
   umask 077
   openssl rand -base64 32 > /etc/tripwright-backup.password
   cat > /etc/tripwright-backup.env <<'END'
   DATA=/srv/tripwright/data
   RESTIC_REPOSITORY=sftp:backup@other.example:/tripwright
   RESTIC_PASSWORD_FILE=/etc/tripwright-backup.password
   KEEP_DAYS=27
   END
   ```

2. Create the repository and make the first backup: `set -a; . /etc/tripwright-backup.env; set +a; restic init && sh deploy/site/backup.sh`
3. Run it every night, with the full path of your copy of the script: `echo '30 1 * * * root set -a; . /etc/tripwright-backup.env; sh /srv/tripwright/deploy/site/backup.sh || logger -p user.err "tripwright backup failed"' > /etc/cron.d/tripwright-backup`
4. Restore once into an empty directory, start a second copy of the site on it, and open a trip:

   ```sh
   restic restore latest:/var/lib/tripwright-backup --tag tripwright --target /srv/tripwright/restored
   chown -R 10001:10001 /srv/tripwright/restored
   ```

A backup does not hold `signing_secret`: after a restore everybody signs in again. A backup leaves on the first night after it is `KEEP_DAYS` old. With 27, what a person deletes is gone within the 30 days that `/privacy` states, even when a run starts late or one night is missed. If you choose another number, or none, change that page.

## What the logs hold

The site logs the kind and place of a failure, not its message, a request or an address: `src/tripwright/platform/server_log.py`. The tunnel in `site/compose.yaml` logs only what stops it, because its error lines carry the address of the request, and a trip's address carries its name. A reverse proxy of your own usually keeps an access log; turn it off or change `/privacy`.

## Limits

One account's AI apps may send 300 messages a minute together; `/oauth/token` and `/oauth/revoke` take 600 a minute from one address. Both numbers and their reasons are in `platform/quota.py`. A call over the limit gets 429 with `Retry-After`. App registrations that nobody approved are dropped after 30 days, and only the newest 5,000 are kept.

When the public address is https, a visitor whom the proxy reports as using plain http is sent to the https page; a write, or a call that carries a token, is refused.

Addresses are those the proxy reports, so set `FORWARDED_ALLOW_IPS` to the proxy's own address; otherwise all visitors count as one.

## When SQLite stops being enough

Trips are in `cloud.sqlite`, accounts and app connections in `identities.sqlite`, the list of trips and signed-out sessions in `trips_index.sqlite`; back these up together. `usage.sqlite` (daily counts) and `spend.sqlite` (what the model cost today) can be lost without harm to anyone's trips. SQLite is for one process on one disk. A sign-in in progress and a code waiting to be exchanged are kept in memory: a restart in those minutes means pressing the button again. Move these to PostgreSQL before any of the following:

- a second process or machine serves the same site, including a rolling deployment that overlaps two versions;
- the platform gives no persistent disk, as on Cloud Run;
- backups must restore accounts and trips to the same moment on different machines.

Until then, do not set `TRIPWRIGHT_DATABASE_URL` here: it moves only the trips, so a new instance would greet everyone as a new person while their trips are still in the database. The server refuses to start with both settings. Leave the database out and back up `TRIPWRIGHT_DATA_DIR` as a whole.
