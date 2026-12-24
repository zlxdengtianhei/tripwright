# Changing a trip in one sentence

A signed-in traveler writes one sentence. The site answers with a draft: every stop before and after, the reasons, the requests it touches and the facts nobody checked. Nothing is stored until the traveler accepts, and an accepted change can be taken back. The website uses `/trips/{id}/changes` (HTML forms); other clients use the JSON interface below, with the same session cookie or a token with the `trip:write` scope.

All three calls are `POST /api/v1/trips/{trip_id}/changes` with a JSON object. The language of messages follows `?lang=`, the language cookie, then `Accept-Language`.

| Send | Get |
| --- | --- |
| `{"sentence": "Lunch an hour earlier on day two"}` (at most 600 characters) | `{"draft": {…}}` after 5 to 20 seconds; wait up to 90 |
| `{"decision": "adopt", "draft": "<draft.id>"}` | `{"trip": {…}, "undo": true}`; the trip has a new version. Sending it twice saves once |
| `{"decision": "discard", "draft": "<draft.id>"}` | `{"trip": {…}, "undo": …}`; the trip is as it was |
| `{"decision": "undo", "version": <trip.version>}` | `{"trip": {…}, "undo": false}`; a new version with the content from before the change |

`trip` is the object `GET /api/v1/trips/{trip_id}` returns. `undo` says whether the current version is a change accepted here and nothing came after it.

**Before the first sentence, tell the traveler where it goes:** the sentence and the trip, notes included, are sent to the model of Anthropic or Google, whichever the site has a key for. The site leaves out text that resembles a password, a door code, or a booking, card or ID number, but it does not catch everything. The website says this above the button (`ask.sends`).

## The draft

```json
{
  "id": "k3J…", "sentence": "…", "base_version": 4,
  "outcome": "change",
  "say": "One or two sentences from the model",
  "changes": [{"change": "changed", "why": "…", "kept_private": [], "lost_private": [],
               "before": {"date": "2027-02-11", "start": "13:00", "end": "14:00", "what": "Lunch", "note": ""},
               "after": {"date": "2027-02-11", "start": "12:00", "end": "13:00", "what": "Lunch", "note": ""}}],
  "titles": [{"date": "2027-02-11", "before": "Old town", "after": "Museums", "kept_private": []}],
  "requests": [{"id": "…", "text": "Never leave before 9:30", "strength": "must", "status": "kept", "checked": false, "reason": "…", "quote": null}],
  "new_requests": ["always a coffee first"],
  "unchecked": ["Opening hours of the café"],
  "refused": []
}
```

- `outcome`: `change` can be accepted. `question` asks something back; send the answer as the next `sentence`, the server remembers the question. `no_change` explains in `say` why nothing changes. `refused` means the trip's own rules did not take what the model proposed; `refused` lists `{code, about}` with the codes `must`, `booked`, `time_taken`, `too_tight`, `decided`, `no_such_day`, `private`, `other`. `time_taken` also has `when` (the time of the stop in the way, which is `about`) and `free` (up to two start times that would work).
- `change`: `added` (no `before`), `removed` (no `after`) or `changed`. Both sides come from the stored plan and the checked draft, not from the model's account of them.
- `requests` holds those the model named and, for a change, every `must` and `forbid` of the days it touches. `status` is the model's claim: `kept`, `given_up` (never a must), `exception` (for a must only with `quote`, the words of the sentence that allow it), or `not_mentioned`. `checked` is true when the service itself found the request met. Show all musts before the traveler accepts, and an exception most clearly.
- `kept_private` is text the model was not shown (a door code, a booking number) that stays in the note although the model wrote something else there. `lost_private` goes with a removed stop.
- All strings are plain text; escape them when you show them.

A trip has one open draft; a new sentence replaces it. Drafts are kept in memory for a day and are gone after a restart.

## Errors

The body is `{"error": code, "detail": message}`; `detail` can be shown as it is. The trip is unchanged in every case.

| Status | `error` | Meaning |
| --- | --- | --- |
| 400 | `invalid_sentence`, `empty_plan`, `invalid_decision` | nothing to work on |
| 409 | `trip_moved` | the trip changed after the draft or the accepted change; say it again |
| 409 | `draft_gone`, `nothing_to_adopt` | the draft was dropped, replaced or holds no change |
| 422 | `refused`, `too_long`, `unreadable` | against what is settled; too long for the model; characters that cannot be stored |
| 422 | `privacy_blocked` | looks like a password, a card or an ID number, which a trip does not take |
| 422 | `kept_from_model` | looks like a password, a door code, or a booking, card or ID number: it is not sent to the model |
| 409 | `no_changes_left` | the free changes of this account are used, on a site that also [plans trips](WEBSITE_PLANS.md); it is said before the model is asked |
| 429 | `budget_spent`, `ask_limit`, `too_fast` | the site's money for the day, this person's sentences for the day, or too many in a minute |
| 503 | `model_unavailable` | no usable answer, or a site without a model key |

## Running it

The site offers this when it has a key for a model:

| Set | Model | On the 21 test sentences, December 2026 |
| --- | --- | --- |
| `TRIPWRIGHT_ANTHROPIC_API_KEY` (or `…_FILE`) | Claude Haiku 5.5, medium effort | the first 20, twice: all right; about $0.0008 a sentence |
| `TRIPWRIGHT_VERTEX_API_KEY` (or `…_FILE`) and `TRIPWRIGHT_GCP_PROJECT` | Gemini 3.8 Flash, low effort | 20 of 21, twice; the miss moved one stop more than asked; about $0.01 a sentence |

With both keys the sentences go to Anthropic, and Google only reads [uploaded guides](WEBSITE_GUIDES.md). The pages name the company that reads them. An answer that does not come within 40 seconds is asked for once more.

`TRIPWRIGHT_MODEL_DAILY_USD` (2) limits what the site spends in a UTC day and `TRIPWRIGHT_MODEL_DAILY_ASKS` (15) how many sentences one person gets an answer to. Both counts are kept in `spend.sqlite` in the data folder, so a restart does not reset them.
