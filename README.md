<h1 align="center"><picture><source media="(prefers-color-scheme: dark)" srcset="docs/assets/logo-dark.svg"><img src="docs/assets/logo.svg" alt="tripwright" width="251" height="64"></picture></h1>

<p align="center">An open-source trip-planning server for AI assistants: it remembers plans across chats, checks transport facts with sources, and creates shareable pages.</p>

<p align="center"><strong>English</strong> | <a href="README.zh-CN.md">简体中文</a> | <a href="https://zlxdengtianhei.github.io/tripwright/">Project page</a></p>

<p align="center"><img src="docs/assets/hero.png" alt="Three phone screens of a real 8-day trip page made by TripWright: the route and the list of days; one day's key times and places to go; the same day's transport legs with a map" width="100%"></p>
<p align="center"><sub>A real 8-day trip (Budapest, Vienna and the Salzkammergut, October 2026), as the page TripWright makes. Names are replaced with codes, and places to stay show only the district.</sub></p>

[Use the hosted site](#use-the-hosted-site), [run your own copy](#run-your-own-copy), or [look at an example trip first](#see-an-example). It also remembers your preferences across chats and records every change. It works with Claude, ChatGPT, Claude Code, Codex and other apps that support MCP (the Model Context Protocol, the open standard that lets AI apps call outside tools). The hosted site is at [trip.guiming.net](https://trip.guiming.net): sign in with Google or GitHub, and each person sees only their own trips. It is new and small; run your own copy if you want your trips on your own server and in your own Git repository.

## What you get

- **Your own travel library, from screenshots.** Send a batch of guide screenshots at once, from Xiaohongshu or anywhere. Your assistant transcribes them, stores the places in your trip and the tips in its records, and later answers draw on them. Ask it to research something, and it records what it found with the source. When a question needs a fact that is not stored, it looks it up and records it. The screenshots themselves are not kept; their transcription is, marked as such.
- **One trip, many chats.** Your preferences, travel companions, decisions and places to see are stored once. Each new message brings back the ones that apply, in any app that is connected to your service.
- **Quick answers on the road, then checked ones.** For a quick question, your assistant first answers from the stored plan and marks what is not checked. It then checks and tells you what changed.
- **Transport facts with their limits.** Each leg comes with departures, transfers, the time window searched and where the data stops. No result means “not found”, never “no service”.
- **A record of every change.** Each accepted change records what changed, who changed it and why. A result computed on an old version cannot overwrite a newer plan. Your trips live in a Git repository that you own.
- **A trip page for your friends.** After each plan change, the service builds a day-by-day page, scans it for private data and publishes it to a public repository that you choose. This step is optional.

Your assistant's model still writes the answers. The service itself (the Docker container) runs no model and makes no decisions: the app you connect (Claude Code, Claude Cowork, a ChatGPT work mode) runs the agents and their roles. TripWright supplies the memory, the sourced facts and the record.

## How it works

```mermaid
flowchart LR
    U(["You"]) -->|"each message"| M["Main agent<br/>calls turn first, writes the answer,<br/>proposes and commits plan changes"]
    M <-->|"7 MCP tools"| S["tripwright service<br/>each turn returns what applies now<br/>and second_part: what to look up next"]
    M -->|"a fact to check"| Q["Researcher<br/>transport, weather, opening hours,<br/>each with its source"]
    M -->|"a draft that changes the plan"| V["Verifier<br/>checks the draft against<br/>everything you asked for"]
    S <-->|"master copy (optional)"| G[("Your private<br/>Git repository")]
    S -->|"scanned pages (optional)"| P["Public trip page"]
```

Your app runs the agents; the service keeps the trip, returns what applies to each message, and names who does the next step. The main agent records what you say itself, in the same `turn` that receives the message: it copies the exact quotes and links them to what you decided earlier. The two helpers are sub-agents in Claude Code. In the Codex build we tested (2026-11-13) a helper cannot be picked by role, so the main agent mostly does their steps itself, as one agent does in a plain chat, following the same `flow`. One of the seven MCP tools receives each message; the others look up facts, propose and commit changes, and read the plan and its history. Without a private repository, the trips stay in a local Git repository on the service's volume.

**From one sentence to a saved plan.** A change is saved only after it passes the service's checks; a refused change is never reported as done. A change that brings in a fact about the outside world that nobody has checked (opening hours, a timetable, the weather, a ticket, a fixed time) follows the mode you choose, asked once and switched in one sentence: proactive (the default) saves it at once; the answer says what is unchecked and ends with one line: proactive mode, the page is being updated (said only when this trip has a public page the user said yes to), reply “undo” to take it back (the assistant works out from the conversation which earlier version you mean, and asks you one question when it cannot tell; after your first undo it mentions the cautious mode once). Cautious saves it only after your next message has arrived, and the question offers up to three options, each with what follows from it, the one recommended and what happens without an answer. Saving does not hold the answer up: the Git copy and the page are updated in the background.

```mermaid
flowchart TD
    A["You: 'skip the café, a walk in the park instead'"] --> B["turn stores your exact words"]
    B --> C["Recorded first as a requirement, preference or fact,<br/>each with the sentence it came from"]
    C -.-> D["Linked to earlier decisions. A decision that rested on<br/>a replaced or expired record is listed for review"]
    C --> E["propose: a draft of the changed day"]
    D -.-> E
    E -->|"conflicts with a must, a booked ticket or a fixed time"| X["Not saved. The answer says the change<br/>did not go through, and asks you"]
    E -->|"no conflict"| F["Verifier checks the draft"]
    F -->|"the change brings in a fact that is not checked"| Y["Proactive (default): saved, the answer says<br/>what is unchecked and how to undo. Cautious:<br/>not saved yet; options and what follows from each"] -->|"you answer, or proactive"| H
    F -->|"passed"| H["commit: a new version that records<br/>what changed, who changed it and why"]
```

**Two situations.** On the road, a short question gets two answers; in a chat app, the second comes after you reply “continue”, or in the same reply. When planning, screenshots become records you can ask about later. In both diagrams, solid arrows were run with real models on 2026-11-12 and 2026-11-13 ([Testing and limits](#testing-and-limits)), except the proactive branch of the save step, run only in test hosts (GPT-6 Luna and GLM-5.3, 2026-11-13), not in an app; dashed arrows are covered by automated tests.

```mermaid
sequenceDiagram
    participant U as You
    participant M as Main agent
    participant S as TripWright
    Note over U,S: On the road
    U->>M: I'm at the station. Can I still make the 16:30?
    M->>S: turn (scenario quick)
    S-->>M: first part, drafted from the stored plan, times marked unchecked
    M-->>U: First part, right away
    M->>S: query, departures for this leg
    S-->>M: sentences with the window searched and where the data stops
    M-->>U: Second part, after checking. What differs comes first
    Note over U,M: Planning with screenshots
    U->>M: 12 guide screenshots
    M-->>M: one transcribed line per image
    M->>S: turn (nature screenshot_extraction, record)
    S-->>M: 12 records in the ledger, none in the plan yet
    U->>M: In a new chat. Which day is the fish soup place closed?
    M->>S: query (kind saved)
    S-->>M: the stored sentence, marked as transcribed from a screenshot
```

## Use the hosted site

1. Open [trip.guiming.net](https://trip.guiming.net) and sign in with Google, GitHub or a code sent to your email address. The pages follow your browser's language (Chinese or English), and you can switch.
2. Start a trip: say where, which days, and a few things that matter to you. To change it, write one sentence on its page. You see before and after, and nothing is saved until you accept.
3. Using the same trip from Claude, ChatGPT, Claude Code or Codex is open only to invited accounts on this site for now. To do that today, run your own copy.

## Run your own copy

Three steps. You need a computer or server that can run Docker, or a Railway account. You do not need a GitHub account for the basic setup.

1. **Give [deploy/SETUP.md](deploy/SETUP.md) to your coding agent** (Claude Code, Codex or similar). It starts the service with Docker (three commands) or on Railway, and prints your connection address, `https://<your-host>/mcp/<key>`. This address is your only login. Anyone who has it can read and change your trips, so treat it like a password.
2. **Recommended: connect GitHub.** These are two separate repositories. A private repository keeps the full record of your trips; without it, they are kept only on the server. A public repository holds only the trip pages that you share, and nothing else; public pages need it. Connecting it publishes nothing by itself: after a plan is saved, the assistant asks once whether that trip gets a page and tells you what goes public (the plan as it is, addresses and names included); only a yes publishes it, and you can take a page down again. The agent runs three commands for each repository, with no restart.
3. **Add the address to your app.** Coding agents add it for you. In Claude and ChatGPT, the account owner clicks **Add** in the app's settings. Then ask: “Use TripWright: which trips are stored?”

**Or deploy on Railway in one click:** [![Deploy on Railway](https://railway.com/button.svg)](https://railway.com/new/template/tripwright) The template builds this repository, with a volume at `/data`, a public domain and a health check. When the deploy is ready, open the service's **Variables** tab and copy `TRIPWRIGHT_ADDRESS`: that is your connection address. Then go on with steps 2 and 3. Details: [deploy/RAILWAY.md](deploy/RAILWAY.md). The agent asks you only for what only you can do: sign in to Railway, type a system password, pay, or click **Add**.

## Connect your assistant

| Where you use it | How it connects | Replies | How we tested it |
| --- | --- | --- | --- |
| Claude Code | `claude mcp add --transport http tripwright <address>` | Two messages: the first part, then the checked part | Claude Code with Claude Sonnet 5.5 and the helper roles |
| Claude (web, desktop, mobile) | Settings, add a custom connector, sign-in “none” | The checked part comes after you reply “continue”, or in the same reply: in both runs on the web the first reply already held the looked-up result | Claude on the web (Ultra plan, Fable 5.2, two conversations); Claude Sonnet 5.5 and Opus 5.5 through the Claude API's MCP connector, which connects from Anthropic's cloud as a custom connector does |
| ChatGPT | Web only: add a custom MCP server under Plugins. It worked on the Free plan; ChatGPT asks before each tool that writes | The first part, then the checked part after you reply; or one message, see below | ChatGPT on the web (Free plan, two conversations); GPT models through Codex |
| Codex | `codex mcp add tripwright --url <address>` | Not measured | Codex CLI with a GPT model: read the trip and changed the plan |
| Cursor and other MCP clients | Streamable HTTP with the same address | Depends on the client | Set up as each client documents |

This is a default you can change. Set `TRIPWRIGHT_REPLY_FLOW=one` when you deploy to get both parts in one reply (see [deploy/README.md](deploy/README.md)); that suits GPT models, while Claude often leaves the first part out. Only quick questions on the road have two parts. Account limits, the steps for each app and problems are in [docs/CONNECT.md](docs/CONNECT.md) and [deploy/CLIENTS.md](deploy/CLIENTS.md).

## Getting the best results

**Two ways to use it.** On the road, ask short questions (“I'm at the station, when is the next train?”): a first answer from your stored plan comes within seconds, or, when the plan stores nothing for that day, one or two sentences the assistant can tell for certain and what it is about to look up; then the checked part, and the saving follows the answer. When planning, send requirements and screenshots: the main agent records them with your exact words before the plan changes, even when the change is held back, and links them to what you already decided; the changed plan is checked before it is saved. When a change brings in a fact that is not checked (a dinner moved to an hour at which nobody has looked up whether the place is open), the proactive mode saves it, says so and takes it back when you reply “undo” (which version is the assistant's call, from the conversation; it asks when two readings fit); the cautious mode holds it back until another message from you has arrived, so the assistant can tell you first and save it when you agree. A gap in the plan itself (a travel time between two stops that nobody gave) is named in the answer and does not hold the change back.

**Use an app that can run sub-agents.** In Claude Code the service names the helper each step needs (in Codex and pi the main agent mostly does these steps itself; see [deploy/CLIENTS.md](deploy/CLIENTS.md#helper-roles-in-each-app)): the main agent writes up what the message states; a researcher checks each fact, and ticket prices and discounts when tickets are still to buy; a verifier checks a changed plan before it is saved. Since 2026-11-19 recording is one step of the main agent's turn instead of a helper of its own, so a new requirement and the plan change it asks for go through in one draft. The service updates the website itself. On quick questions on the road the main agent looks the fact up itself, by design (you ask, it answers directly; a background researcher is optional): in Claude Code with Sonnet it answered in about 15–20 seconds, correctly, in 3 of 3 runs.

**A plain chat works too.** In ChatGPT or Claude chat one agent does the roles in turn: the service gives it the order for each situation (`state(view="role", role="single")`) and each role's steps. The checked answer comes after you reply “continue” or in the same reply, and the service sends back the requirements that apply with every message.

**Many screenshots.** Both apps take about 20 images per message (ChatGPT: 20 files per message, 20 MB per image, 3 uploads per day on the free plan; Claude: 20 images per message, 10 MB and 8000 × 8000 pixels per image). Send them in batches of up to 20. Neither app's help pages list ZIP among the formats a chat accepts, so do not zip them for a chat; to make them smaller, save smaller images or crop the empty parts, as long as each stays within the limit. For more, save them to one folder (on iPhone, in Files) and give the folder to Claude Code or Codex.

## See an example

[examples/trip-2026-10-central-europe.yaml](examples/trip-2026-10-central-europe.yaml) is a real 8-day trip, put together from a page its owner already published, plus a trip log of what the owner typed on the road. To build its ten pages on your computer (Python 3.11+ and [uv](https://docs.astral.sh/uv/)):

```bash
uv sync --extra dev
uv run python -m tripwright.site.example examples/trip-2026-10-central-europe.yaml out
```

Open `out/index.html`. The page has an EN / 中文 switch. `out/log.html` is the trip log: what the traveler typed on the road, how it was handled then, and what TripWright does with such a message now. The [project page](https://zlxdengtianhei.github.io/tripwright/) shows more. To see the program's output for a made-up trip without this repository, run `pip install tripwright` ([PyPI](https://pypi.org/project/tripwright/), Python 3.11+) and then `tripwright demo`.

## Testing and limits

- **Claude through the API (2026-11-12).** Anthropic's cloud connected to a test deployment through the Claude API's MCP connector and ran ten conversations, in English and Chinese: first use; a question on the road; moving a dinner and noting an allergy; saving three screenshots, then finding them again in a new chat; a planning request with a new requirement. Claude Sonnet 5.5 passed 45 of 48 runs and Claude Opus 5.5 passed 6 of 6. Each run started from a fresh service with a fictional trip. In both Opus planning runs, Claude recorded the requirement and then asked before saving, because the plan left no time to get from dinner to the walk. In 2 of 12 Sonnet planning runs, Claude changed the plan without first recording the request as a requirement; the message itself is still stored.
- **Claude Code with the helper roles (2026-11-12, Claude Sonnet 5.5).** Twelve screenshots sent at once: the requirements agent read and transcribed them, the main agent stored all 12 from that transcription, and all 12 were found again, in 3 of 3 runs. Plan changes: the new requirement was recorded before the plan in 6 of 6 runs, and a changed plan was saved only after the verifier had checked it. On a one-line change the main agent sometimes records the requirement itself instead of sending it to the requirements agent (2 of 3 runs); it is recorded correctly either way.
- **Claude and ChatGPT on the web (2026-11-12 and 2026-11-13, one conversation each per day, in Chinese, a fictional trip).** Both read the stored trip, answered a question on the road from the service without a web search, moved a dinner and recorded an allergy. On 2026-11-12 both saved the moved dinner first and said afterwards that nobody had checked whether the place is open at the new hour. On 2026-11-13, on the service that waits for the user (the cautious mode, then the only one), both said first which fact was unchecked and asked, and saved the dinner only after the reply “可以，照这样存” (yes, save it like that); in ChatGPT's run the service saved the allergy first as a version of its own, and the plan after the reply. ChatGPT's “suspicious instructions” warning did not appear on 2026-11-13. The question on the road: on 2026-11-12 Claude's checked part came after “continue” and ChatGPT answered in two parts; on 2026-11-13 neither asked for “continue”: Claude answered from the plan and checked in the same reply, and ChatGPT gave no latest time and asked which real gallery was meant. The service can only check that `turn` received a further message, with different words, after the change was proposed: it cannot read what the assistant told the user, or whether the message agrees. In test hosts on 2026-11-13, 9 of 9 conversations (GPT, GLM and Claude Fable 5.2, three each) saved nothing before the user's next message; 8 saved after the reply, and one draft was refused by another check. The proactive mode and the options in the question are newer than these runs and have not been run in an app.
- **Where you are, in a quick question.** When the assistant passes on a question that names a stored place as your location (“can I get into the airport?”) and nothing in the words says you are there, the quick first reply names both places, counts from where the plan has you at that time, and asks you to say if you are already at the place you named. This is covered by automated tests in Chinese and English (2026-11-13), not yet re-run with a live model.
- **Recording since 2026-11-19.** The runs above used a separate requirements helper; since 2026-11-19 the main agent records what the message states in `turn` itself (three roles: main, researcher, verifier). The measurements below are kept as they were taken.
- **Also tested:** the Codex CLI with a GPT model; GPT, GLM and Kimi models in a test chat host; the MCP conformance checks; about 1,600 automated tests.
- **Deployment.** From the first Docker command to a ready service took about 13 seconds when a low-cost model followed SETUP.md alone. On Railway, a real account was ready 59 seconds after upload. Connecting a private GitHub repository with a deploy key, and upgrading an older installation, were done on a real server.
- **Trip pages.** The scan replaces names with codes and shows places to stay by district only. If it finds something like a booking number, it publishes nothing for that build. After you connect a public repository, every trip is published by default; set `off: true` in the trip's `share.yaml` to stop one.
- **Transport data** comes from [Transitous](https://transitous.org/sources/), [Open-Meteo](https://open-meteo.com/) and [Nominatim / OpenStreetMap](https://www.openstreetmap.org/copyright). It is mostly timetables, not live data; for a region Transitous lacks, you can run your own MOTIS with that region's timetable ([docs/transit-sources.md](docs/transit-sources.md), [中文](docs/transit-sources.zh-CN.md)). Coverage is not worldwide, and the end of timetable data is detected only for Austria. By default the service sends at most 720 Transitous route requests per rolling 24 hours. Fares are not looked up by the service: it gives prefilled Skyscanner, Google Flights and Booking.com search links and records the prices the app finds, with the time. Details: [docs/DATA_SOURCES.md](docs/DATA_SOURCES.md).
- **Privacy.** Your trips and messages are stored where the service runs: on your own server if you deploy it, or on the hosted site's server. Your Git host, your client app and each data source handle data under their own terms. Logs may contain message text; limit who can read them. Never put unreviewed personal trips or keys in a public repository.

## Documentation

- [deploy/SETUP.md](deploy/SETUP.md): the runbook for your coding agent. [deploy/README.md](deploy/README.md): settings and Docker reference. [deploy/RAILWAY.md](deploy/RAILWAY.md): Railway.
- [deploy/CLIENTS.md](deploy/CLIENTS.md) and [docs/CONNECT.md](docs/CONNECT.md): connect each app; local mode without a service.
- [docs/FORMAT.md](docs/FORMAT.md): the trip repository format. [docs/DATA_SOURCES.md](docs/DATA_SOURCES.md): data sources.
- Tests: `uv run pytest -q`.

## License

The code is under the [MIT license](LICENSE). Upstream data and service terms apply separately; the MIT license gives no commercial rights to the Transitous public API.

<!-- mcp-name: io.github.zlxdengtianhei/tripwright -->
