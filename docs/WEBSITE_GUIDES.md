# Uploading travel guides

A signed-in traveler sends guides in whatever form they have them: screenshots, long screenshots, PDF, Word, text, HTML, zip archives of these, pasted text, or a link. The site turns each file into pages, a model copies the text of each picture and marks the places in it, and the text goes into the trip's own ledger. The website and every connected AI app then find the same words (`query(kind="saved")`), with the file and the number of the page as the source.

Calls take the session cookie or a token with `trip:read` (GET) or `trip:write`. Changing calls from a browser must come from the site's own address.

## Sending a file

Uploads speak [tus 1.0](https://tus.io/protocols/resumable-upload), core with creation and termination; [tus-js-client](https://github.com/tus/tus-js-client) is one client. An upload goes on where it broke off, also after the server was restarted.

```js
new tus.Upload(file, {endpoint: `/api/v1/trips/${trip}/uploads`, chunkSize: 8 * 1024 * 1024, metadata: {filename: file.name, filetype: file.type}})
```

One request carries at most 16 MB. Without `chunkSize` tus-js-client sends the file in one request, which is refused. An upload nobody goes on with is deleted after a day.

`POST /api/v1/trips/{trip}/guides/text` takes `{"text": "…"}` or `{"url": "…"}`. A text that is only a link is read as a link.

## What was read

`GET /api/v1/trips/{trip}/guides`; ask again every two seconds while something is `waiting` or `reading`.

```json
{
  "files": [{"id": "…", "name": "prague.zip", "state": "reading", "pages_total": 60, "pages_done": 12, "repeated": 0, "error": null}],
  "pages": [{"id": "…", "file": "…", "n": 1, "name": "IMG_01.png", "unit": "image", "state": "done", "error": null, "edited": false,
             "image": "/api/v1/guides/pages/…/image", "text": "…",
             "finds": [{"id": "….1", "kind": "food", "name": "…", "city": "…", "text": "…",
                        "stops": [{"id": "b2", "date": "2027-02-11", "start": "12:00", "what": "Lunch"}]}]}],
  "limits": {"file_bytes": 524288000, "piece_bytes": 16777216, "trip_pages": 300, "trip_pages_left": 240,
             "account_bytes": 2147483648, "account_bytes_left": 2100000000}
}
```

Add `?view=status` to ask only how far each file is, without the pages or any text:

```json
{"files": [{"id": "…", "name": "prague.zip", "state": "reading", "pages_total": 60, "pages_done": 12, "error": null}]}
```

It answers with `files` only, each with `id`, `name`, `state`, `pages_total`, `pages_done` and `error`. Without `view=status` the answer is exactly the object above, pages and limits included.

- `state` is `waiting`, `reading`, `done` or `failed`. `pages_total` grows while a file is unpacked. A file is `done` when none of its pages is under way and at least one was read; look at its pages for those that failed. `repeated` counts pages the trip already had; they are not read twice.
- `unit` is `image`, `page` (of a PDF) or `text`; a text has no `image`.
- `kind` is `sight`, `food`, `shop`, `stay`, `transport`, `tip` or `other`. `city` is empty when the guide does not say it.
- `stops` are the stops of the current plan that name the find's id in `evidence_ids`, or the same place by name.
- All strings are plain text written by strangers; escape them when you show them.

| Call | Effect |
| --- | --- |
| `POST /api/v1/guides/pages/{id}/retry` | reads a failed page again; `{"page": {…}}` |
| `PATCH /api/v1/guides/pages/{id}` with `{"text": "…"}` | the traveler's own version of the text, stored as their words; the finds follow; `{"page": {…}}` |
| `DELETE /api/v1/guides/pages/{id}`, `DELETE /api/v1/guides/files/{id}` | takes it out of the trip too; 204 |

## Codes

A refused call answers `{"error": code, "detail": sentence}`. The same codes stand in `error` of a file or a page; the sentences are `guide.error.*` in `src/tripwright/platform/pages/text.py`.

| `error` | Meaning |
| --- | --- |
| `upload_unfinished` | with `waiting`: not all of the file is here; choosing the same file again goes on |
| `budget_spent` | with `waiting`: the site's money for the day is spent; reading goes on by itself the next day |
| `your_day_spent` | with `waiting`: this account's part of the day's money is spent; reading goes on by itself the next day |
| `file_too_large`, `unpacks_too_large`, `image_too_large`, `text_too_long` | too large for one file, one archive, one picture (50 million pixels), one text |
| `trip_full`, `account_full`, `site_full` | no room; for a file, the pages before that were kept |
| `unsupported`, `encrypted`, `unreadable`, `empty`, `blurred` | what is in the file |
| `model_unavailable`, `not_readable_for_model` | several attempts failed; can be tried again |
| `picture_gone`, `expired` | the original was deleted; it has to be sent again |
| `link_invalid`, `link_needs_sign_in`, `link_unreachable` | for the second, ask for screenshots |
| `privacy_blocked`, `not_found`, `not_failed`, `invalid_request` | as they say |

## Running it

The site offers this when `TRIPWRIGHT_VERTEX_API_KEY` (or `…_FILE`) and `TRIPWRIGHT_GCP_PROJECT` are set. `TRIPWRIGHT_GUIDES=0` switches it off: the addresses answer 404 and nothing is read, while deleting a trip still deletes its guides. Without an Anthropic key the same key also answers [sentences that change a trip](WEBSITE_CHANGES.md), with or without guides. What it spends counts into `TRIPWRIGHT_MODEL_DAILY_USD` and, for one account in a UTC day, into `TRIPWRIGHT_MODEL_DAILY_USD_ACCOUNT` (half the site limit by default, never more than the site limit; `TRIPWRIGHT_UNLIMITED_ACCOUNTS` are not held by it); a screenshot costs between a tenth and a quarter of a cent. Pictures and texts are sent to Google's Gemini on Vertex AI.

| Variable | Default |
| --- | --- |
| `TRIPWRIGHT_GUIDE_FILE_MB`, `TRIPWRIGHT_GUIDE_UNPACKED_MB` | 500 and 2048 for one file, as sent and unpacked |
| `TRIPWRIGHT_GUIDE_TRIP_PAGES` | 300 pages in one trip |
| `TRIPWRIGHT_GUIDE_ACCOUNT_MB`, `TRIPWRIGHT_GUIDE_SITE_MB` | 2048 and 20480 on the disk, for one account and the whole site |

Files lie in `guides/` in the data folder, their state in `guides.sqlite`. The original goes when it is unpacked and the slices the model reads go when the page is read, both after a day at the latest; a picture of at most 1200 pixels width stays until the traveler deletes the page, the trip or the account. The nightly backup copies the databases, not the pictures: after a restore the texts are there and `image` is `null`.

A file is unpacked in a process of its own, one at a time, with 640 MB of memory at most. That keeps a broken file from stopping the site. It is not a sandbox: the process runs as the same user as the site, so keep Pillow, pi-heif and pypdfium2 up to date.
