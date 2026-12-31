# Having the site plan a trip

A signed-in traveler has a trip with its dates, areas and requests, perhaps with [uploaded guides](WEBSITE_GUIDES.md), and presses one button. The site then plans every day in the background, which takes half a minute to three minutes, and stores the result as a new version of the trip. Each stop has its place on the map and, where a guide was used, the guide as its source. The new version can be taken back like [a change from one sentence](WEBSITE_CHANGES.md).

Calls take the session cookie or a token with `trip:read` (GET) or `trip:write`. Changing calls from a browser must come from the site's own address.

## Calls

| Call | Effect |
| --- | --- |
| `POST /api/v1/trips/{trip}/plan` | starts, 202; while a plan is under way it answers with that one, however often it is called |
| `POST /api/v1/trips/{trip}/plan/stop` | stops it; the trip stays as it was |
| `GET /api/v1/trips/{trip}/plan` | how far it is; ask again every two seconds while it is `waiting` or `working` |
| `GET /api/v1/account/allowance` | `{"plans_left": 1, "changes_left": 5, "unlimited": false}`; both numbers are `null` for an account without a limit |
| `POST /api/v1/trips` with `"plan": true` | makes the trip and starts; the answer has the state in `planning`. When it could not start, the trip is there all the same and `planning.error` says why |

The first three answer with

```json
{"state": "working", "step": "draft", "started": "2026-12-24T18:41:07Z", "error": null, "detail": null, "left": 1}
```

- `state`: `idle` (never asked for), `waiting` (for its turn, or until the guides just sent are read, ten minutes at most), `working`, `done`, `failed` or `stopped`.
- `step`, while it is `working`: `requests`, `places`, `draft`, `check`, `fix`, `save`. After `fix` comes `check` again.
- `error` is a code, `detail` the sentence for it in the reader's language. `left` is how many free plans the account still has.

With guides, make the trip first, upload them, then call `POST …/plan`: a plan that has begun does not take in what is uploaded later.

## What happens

1. `requests`: a model puts the requests in order: musts, wishes, people, tickets with their times.
2. `places`: the site looks up where the places from the guides are. It asks [Photon](https://photon.komoot.io) and then [Nominatim](https://nominatim.openstreetmap.org), at most one request a second for the whole site, and keeps each answer for all trips. Guides are looked up as soon as they are read. A place no map knows does not stop the plan; it is listed under what is still to be checked.
3. `draft`: a model makes the whole plan from the requests, the guides and rough travel times.
4. `check`: the program looks for missing days, stops at the same time, ways that are too long, tickets that would be missed, restaurants used twice and sources that do not fit. The trip's own rules are applied as for any other change. A second model that did not make the plan reads it once against the requests.
5. `fix`: what was found goes back to the first model, at most twice; twice more if the trip's rules still refuse the plan.
6. `save`: a new version. What is still not certain stands in the trip's `pending_checks`.

Stops the traveler added and bookings stay as they are, and the plan goes around them. Planning again replaces only what the site had planned. Opening hours and prices are not looked up; they are listed for the traveler to check.

One plan is given up after 12 questions to the model, 5 minutes or 0.40 US dollars. Each step is stored, so a restarted server goes on with the step it was in and at most repeats the question that was out. Two trips are planned at a time, the others wait.

## Free use

An account gets one plan and five accepted changes from one sentence. A plan counts when it is saved; one that failed or was stopped does not. A draft does not count, and taking something back does not return the use. Editing by hand has no limit.

It is counted by the ways to sign in, so joining an account or deleting it does not start the count again; after a deletion it is kept for 30 days. A browser gets two free plans in 30 days and a network five in a day. All of this is stored in a scrambled form.

## Codes

A refused call answers `{"error": code, "detail": sentence}`. The sentences are `plan.error.*` in `src/tripwright/platform/pages/text.py`.

| `error` | Meaning |
| --- | --- |
| `no_plans_left` (409) | the free plan was used |
| `browser_full`, `network_full` (429) | the share of this browser or network was used |
| `already_planning` (409) | another trip of this account is being planned |
| `empty_plan` (400) | the trip has no days |
| `budget_spent`, `your_day_spent` | with `failed`: the site's money for the day is spent, or this account's part of it |
| `too_large`, `took_too_long` | with `failed`: it reached a limit of one plan |
| `model_unavailable`, `refused`, `expired`, `other` | with `failed`: no usable answer; no plan that the trip's rules take; the server was down for a day; an error of the site |

`POST /api/v1/trips/{trip}/changes` answers `no_changes_left` (409) when the five changes are used.

## Running it

The site offers this with a key for Gemini, `TRIPWRIGHT_VERTEX_API_KEY` (or `…_FILE`) and `TRIPWRIGHT_GCP_PROJECT`. `TRIPWRIGHT_PLANNER=0` switches it off: the addresses answer 404, changes from one sentence have no limit but the daily one, and deleting a trip still deletes what was stored about its plan. A week with twenty screenshots costs 14 to 20 cents, a weekend without guides 2. It counts into `TRIPWRIGHT_MODEL_DAILY_USD`: the default of 2 dollars is enough for about ten large plans a day.

A network is the address the proxy reports. Set `FORWARDED_ALLOW_IPS` to the proxy's own address, or all visitors count as one network.

| Variable | Default |
| --- | --- |
| `TRIPWRIGHT_FREE_PLANS`, `TRIPWRIGHT_FREE_CHANGES` | 1 and 5 for one account |
| `TRIPWRIGHT_FREE_PLANS_BROWSER` | 2 from one browser in 30 days |
| `TRIPWRIGHT_FREE_PLANS_NETWORK` | 5 from one network in 24 hours |
| `TRIPWRIGHT_UNLIMITED_ACCOUNTS` | nobody. Accounts without these limits and without the daily money and sentence limits, separated by commas, each as `provider:id`, for example `github:1234567`. What they spend is kept under their own account and is not taken from the site's daily total. The cap of one plan and the requests-per-minute limit still hold |

The state of a plan is in `plans.sqlite`, the places in `places.sqlite`, the count in the main database.
