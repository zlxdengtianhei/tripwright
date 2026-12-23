# Run a site where people sign in

`python -m tripwright.platform.cloud_server` serves one website and one `/mcp` address for many people. Each person signs in with GitHub or Google and sees only their own trips. AI apps get access through a browser sign-in; nobody copies a key. For a personal service with one secret address, use [SETUP.md](SETUP.md) instead.

## Settings

| Variable | Value |
| --- | --- |
| `TRIPWRIGHT_UNIFIED_WORKSPACE` | `1`: accounts, trips and the seven tools behind sign-in. |
| `TRIPWRIGHT_PUBLIC_ORIGIN` | The address people open, for example `https://trip.example.com`. It decides the callback addresses, the token audience and whether cookies are `Secure`, so it must be the public `https://` address even when a tunnel or proxy forwards plain HTTP. Changing it later disconnects every AI app. |
| `TRIPWRIGHT_DATA_DIR` | A persistent directory. It holds the signing key, accounts, app connections and trips; losing it signs everyone out and loses their trips. |
| `TRIPWRIGHT_GITHUB_CLIENT_ID`, `TRIPWRIGHT_GITHUB_CLIENT_SECRET` | From a GitHub OAuth App with callback `<origin>/auth/oauth/github/callback`. |
| `TRIPWRIGHT_GOOGLE_CLIENT_ID`, `TRIPWRIGHT_GOOGLE_CLIENT_SECRET` | From a Google OAuth web client with redirect URI `<origin>/auth/oauth/google/callback`. |

Every value can come from a file instead: append `_FILE` to the name and give the path. A sign-in button appears only when both of its values are set; one without the other stops the start.

Do not set `TRIPWRIGHT_SITE_PASSCODE` on this site. The passcode page stands in front of `/mcp` and `/oauth/*` too, and an AI app cannot fill it in.

## Connect an AI app

Give the app `<origin>/mcp` and choose OAuth if it asks. The app opens a browser, the person signs in and allows it, and the app keeps the connection until 30 days pass without use. Someone who has no trip yet can start in the AI app; the first saved plan then appears on the website.

The app is identified by its published client document (Claude and ChatGPT do this) or by dynamic registration. The server must be able to reach `claude.ai` and `chatgpt.com` over HTTPS to read those documents. An app token opens trips only; it cannot link sign-ins or merge accounts.

To test on your own computer without GitHub or Google, set `TRIPWRIGHT_ENABLE_LOCAL_TEST_AUTH=1` with a `http://127.0.0.1:<port>` origin. The server refuses this setting on any other address.

## When SQLite stops being enough

Accounts and app connections are in `identities.sqlite`, the list of trips and signed-out sessions in `trips_index.sqlite`. One process on one disk is what they are for. A sign-in in progress and a code waiting to be exchanged are kept in memory: a restart in those minutes means pressing the button again. Move these to PostgreSQL before any of the following:

- a second process or machine serves the same site, including a rolling deployment that overlaps two versions;
- the platform gives no persistent disk, as on Cloud Run;
- backups must restore accounts and trips to the same moment on different machines.

Until then, do not set `TRIPWRIGHT_DATABASE_URL` here: it moves only the trips, so a new instance would greet everyone as a new person while their trips are still in the database. The server refuses to start with both settings. Leave the database out and back up `TRIPWRIGHT_DATA_DIR` as a whole.
