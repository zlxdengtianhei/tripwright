# Set up TripWright: instructions for the user's agent

You are the agent setting up a personal TripWright service. Do the work for the user; do not make them edit configuration files or move repositories by hand. The service has one login credential: the key in its MCP address.

## 1. Ask two questions and choose

1. “Which AI apps will you use?”
2. “Do you have a computer that stays on?”

- **Docker** is simplest for coding clients on that computer. Claude, ChatGPT and phone apps also need an HTTPS tunnel.
- **Railway** needs no always-on computer and gives a stable HTTPS address. It can cost money.
- Assume the user has a GitHub account. With the two questions, say in one sentence that after setup the trips can also be kept in their private GitHub repository; section 3 says how to recommend and connect it. Without one the service still works; the trips are then kept only in a local Git repository on its data volume.

Only the user may do these things; wait when one is needed. Everything else is the agent's job.

- Create a Railway account and confirm the browser page opened by `railway login`; pay or verify the account if needed.
- Enter the system password once while Docker is installed. The agent does the installation steps below.
- Run `gh auth login` when a private GitHub repository is wanted.
- Click **Add** or **Create** in Claude and ChatGPT, and approve any paid plan.
- Accept Docker Desktop's license personally if choosing it; the agent must not accept it for the user.

## 2A. Docker: three commands to start

If Docker is absent, install it as the agent:

- **Linux:** `curl -fsSL https://get.docker.com -o install-docker.sh`; inspect with `sh install-docker.sh --dry-run`; then ask the user for the password and run `sudo sh install-docker.sh`.
- **macOS:** prefer `brew install colima docker`, then `colima start`. This needs neither a Docker account nor Docker Desktop's license agreement.

Run from any folder; no environment variables, source checkout, data-directory setup or `sudo` is needed:
```bash
docker build -t tripwright https://github.com/zlxdengtianhei/tripwright.git
docker run -d --name tripwright --restart unless-stopped -p 127.0.0.1:8000:8000 -v tripwright-data:/data tripwright
docker exec tripwright tripwright address     # http://localhost:8000/mcp/<key>
```

The first command uses the Dockerfile at the repository root. The named volume keeps `/data/remote`, including the generated URL key and local trips. The commands here use the container name `tripwright`; if the service runs under another name, use that name. Check `curl -s http://localhost:8000/readyz` for `"ready":true`. With a different published host port, use that port here, and add `--base http://localhost:<port>` to every `address` command below; without it the address points at port 8000, which may be another service.
Confirm MCP itself (the variable hides the key from the command's output):
```bash
address=$(docker exec tripwright tripwright address)   # another host port: add --base http://localhost:<port>
curl -s -o /dev/null -w '%{http_code}\n' "$address" -H 'Content-Type: application/json' \
  -H 'Accept: application/json, text/event-stream' \
  --data '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"setup-check","version":"0"}}}'
```
`200` means MCP is connected.
For Claude, ChatGPT or a phone, use one of these and then `docker exec tripwright tripwright address --base <https://public-origin>`:

- **Tailscale Funnel:** `tailscale funnel 8000`; stable address, account required.
- **Cloudflare Quick Tunnel:** `cloudflared tunnel --url http://localhost:8000`; no account, but its address changes every time. Use Funnel or Railway for a stable address.

Localhost and tunnel addresses work at the same time; a changed tunnel origin needs no restart or variable change.

## 2B. Railway: the same short setup

Install the Railway CLI, ask the user to complete `railway login`, clone the public source, then run:

```bash
railway init --name tripwright
railway add --service tripwright
railway volume add --mount-path /data
railway domain
railway up --detach
railway ssh -- tripwright address
```

The root Dockerfile is detected automatically; set neither a Dockerfile variable nor a key-generation switch. Keep the volume at `/data`. Check `https://<your-domain>/readyz` for `"ready":true`, then run the MCP initialize check above with `address=$(railway ssh -- tripwright address)`.
Railway offers a trial and paid plans; show the user [current pricing](https://railway.com/pricing) before any payment. A limited trial can restrict outbound network access.

## 3. Recommended: three commands to connect a private repository

Tell the user what this step does: with a private GitHub repository, everything the service records about a trip (the plan, preferences, what was said on the road) is also saved in the user's own account. Without it, all of that is kept only on the server.

Look at where you are running before you recommend it:

- **You can run commands where the service runs** (Claude Code, Codex, Cursor or another coding agent with a shell; for Railway, a shell where `railway` is logged in): run `gh auth status`, tell the user what this step does and recommend connecting now. If `gh` is not logged in, ask whether they will run `gh auth login`; when `gh` is ready, run the commands below. Install `gh` first when it is missing.
- **You cannot** (a chat app is guiding the setup and has no shell): do not walk the user through the commands by hand. Tell them where to do it: start Claude Code or Codex on the computer that runs the service (for Railway, any computer where `railway` is logged in) and give it this section.

If the user skips this step, or set the service up another way, say it plainly: “Your trips, private details included, are kept only on the server: in the service's Docker volume (the one named in section 2, `tripwright-data` by default), or in the Railway volume. Nothing is uploaded to GitHub. They are copied to your private repository only after you connect one; you can do that later, and the existing trips go with it.” Then show the backup command in section 5. If they ask for a page to share, that is section 3A: it needs GitHub, not the private repository.

Ask for the GitHub owner (the user's GitHub username, or an organization they own) and use `tripwright-trips` as the repository name. If needed, ask the user to run `gh auth login`. Create an **empty** private repository:

```bash
gh repo create <owner>/tripwright-trips --private
docker exec tripwright tripwright repo key | gh repo deploy-key add - --allow-write -t tripwright -R <owner>/tripwright-trips
docker exec tripwright tripwright repo connect git@github.com:<owner>/tripwright-trips.git
```

On Railway, replace the two `docker exec tripwright` prefixes with `railway ssh --`:

```bash
railway ssh -- tripwright repo key | gh repo deploy-key add - --allow-write -t tripwright -R <owner>/tripwright-trips
railway ssh -- tripwright repo connect git@github.com:<owner>/tripwright-trips.git
```

`repo key` prints only the public key and reuses it on later calls. `repo connect` pushes existing local trips to an empty remote, adopts a remote trip when local has none, and a running service applies either connection on its next request or health check—no restart. If both have trips, it refuses and changes neither. Switching remotes uses the same checks; never move the mirror manually.

Check `/readyz` for `"storage":"remote"`. Other SSH Git hosts work too; set `TRIPWRIGHT_KNOWN_HOSTS` when the service cannot obtain their host keys itself.

## 3A. Optional: three commands for public trip pages

Public trip pages need GitHub: this guide publishes them through a public GitHub repository with GitHub Pages, and the service makes no public page until this step is done. A user who wants a page to share must connect it; the private repository of section 3 is not needed for it.

As in section 3, `gh` must be logged in (`gh auth status`); if it is not, ask the user to run `gh auth login`. Ask the user first: this makes a public repository in their account that holds only the trip pages (it is not the private trip repository and not the TripWright code repository). A free GitHub account can serve Pages only from a public repository, so whatever a page shows is public: anyone can read it in the repository or with a page's link. Connecting publishes nothing by itself: after a plan is saved, the assistant asks once whether that trip gets a page and says what goes public (the plan as it is, with addresses, the names of the people travelling, where they stay, the departures found and how many travel); only a yes publishes it. The scan before each push stops only keys and tokens, payment card numbers, identity document numbers and booking or ticket references. The trips themselves stay in the private repository, or on the service's volume when there is none. Then create a separate **empty public** repository, add the distinct public-page deploy key, connect, and turn on Pages last. GitHub refuses Pages for an empty repository (“The main branch must exist”), and `share connect` pushes the first commit:
```bash
gh repo create <owner>/tripwright-pages --public
docker exec tripwright tripwright share key | gh repo deploy-key add - --allow-write -t tripwright-pages -R <owner>/tripwright-pages
docker exec tripwright tripwright share connect git@github.com:<owner>/tripwright-pages.git
gh api -X POST repos/<owner>/tripwright-pages/pages -f 'source[branch]=main' -f 'source[path]=/'
```
On Railway, replace `docker exec tripwright` with `railway ssh --`. `share connect` verifies a push, publishes once each existing trip the user has said yes to, lists the others (one line per trip) and prints the URL shape; no restart or token is needed. In our test with a real public repository, a page showed a committed change within a minute.
A trip publishes only after the user's yes: the assistant records the answer, and the service writes it into `trips/<trip>/share.yaml` (`publish: true`, with a random `path`). From then on every committed version of that trip publishes after about 20 quiet seconds. `publish: false` stops the updates and leaves a page that is already online as it is; `off: true` removes the page; editing `path` moves it. A trip that had a page before this rule (a `path` and no `publish`) keeps that page as it was, without updates, until the user answers; the assistant asks about it once. `redact: true` brings back the older page that shows people as codes and a place to stay only by its district, with its stricter scan. The categories the scan stops are listed in one place, `PUBLIC_BLOCKS` in `src/tripwright/site/privacy.py`. Optional `english`, `intro`, `route` and `changes` match the example file; optional `theme` picks the page scheme (a folder under `src/tripwright/site/themes/`, default `atlas`). `tripwright share status` shows the outcome; a failed publish is tried again by running `share connect` once more, or after the next plan commit. A per-trip `repository` needs another deployment or manual publication.

Optional `extra_links` lists companion pages published in sibling folders of the same public-page repository at the end of the top navigation bar and in an "Other pages / 另做的页" section on the trip home page. Each entry has `{slug, title_zh, title_en, href}`; `href` accepts only relative paths or same-site `https` URLs (other domains, `javascript:` and key-like query parameters are skipped with a reason in the publish receipt), and titles and URLs go through the same privacy scan:
```yaml
extra_links:
  - {slug: budget-2027, title_zh: 花费计算器, title_en: Budget calculator, href: ../budget-2027/#calc}
```

## 4. Add the address to each AI app

The printed address is a password: anyone holding it can read and change the trips. It may be printed in the user's own terminal; paste it only into the user's own AI apps, never into issues, shared chats or a repository.

Follow [CLIENTS.md](CLIENTS.md) for each app named in step 1. The agent configures coding clients. The user clicks **Add** or **Create** in Claude and ChatGPT. Authentication is **none**; the key is already in the address.

Ask each client: “Use tripwright: which trips are stored?” Confirm that it calls a TripWright tool.

## 5. Later

- **Replace a leaked key, Docker:** `docker exec tripwright rm /data/remote/url-key && docker restart tripwright && docker exec tripwright tripwright address`
- **Replace a leaked key, Railway:** `railway ssh -- rm /data/remote/url-key && railway up --detach && railway ssh -- tripwright address`
- Replace the old address in every client after either command.
- **Upgrade Docker:** build again, stop and remove the container, then run the same `docker run` command; the named volume and key remain.
- **Upgrade Railway:** `railway up --detach` after pulling the source.
- **Back up without GitHub:** `docker exec tripwright tar czf - -C /data remote > tripwright-backup.tgz` (or `railway ssh -- tar czf - -C /data remote > tripwright-backup.tgz`). The backup contains the URL key and trips; protect both.

## 6. Troubleshooting

| Symptom | What the agent does |
| --- | --- |
| `/mcp` or a wrong-key URL returns 404 | Print a fresh address with `tripwright address`; do not add headers or change Host settings. |
| `/readyz` is not ready | Read `kind` and `hint`; show them to the user and apply the matching row below. |
| `auth` or `key_file` | Check the repository address and that the **public** key from `repo key` has write access. Never paste the private key into a variable. |
| `branch` or `config` | Check the branch. Use an empty remote or a TripWright repository; `repo connect` refuses destructive conflicts. |
| `network` | Check outbound networking; GitHub SSH uses port 443. A limited Railway trial may require user verification. |
| `protected` or `blocked` | Allow the deploy key to push the branch; saved writes retry after the fix. |
| A changed tunnel address stops working elsewhere | Run `address --base <new-origin>` and update clients; the service itself needs no restart. |
| A later start says the data directory is new and empty | The volume is missing or replaced; restore the backup before writing new trips. |
