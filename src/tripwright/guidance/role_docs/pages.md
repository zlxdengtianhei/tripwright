# TripWright Dynamic Page & Canvas Authoring Guide (On-Demand Role Reference)

1. Declare interactive modules (`budget`) and personalized topic pages (`topic`) through `propose(canvases=[...])` so plan updates and page changes commit and undo in the same version transaction.
2. Reference verified ledger prices via `fare_id` or inline `:fare[fare_id]` tokens; never hardcode unverified numeric amounts in formulas or prose unless explicitly marked as an assumption.
3. Keep user-facing pages focused on conclusions, interactive calculators, and requirement-to-evidence traceability — omit internal AI price-comparison drafts and reasoning scratchpads.
4. Reuse existing slugs when updating a topic page instead of spawning duplicate standalone pages.

## PageDoc v1

Pass each page directly in `propose(canvases=[...])`. Use a unique `slug` (2–32 characters from `[a-z0-9-]`, starting and ending with a letter or digit) and a `title` with `zh` and `en`. To delete, send only `{"slug":"demo","delete":true}`.
`kind` defaults to `topic`. Use `module`, `topic` or `graph` (`compare` becomes `topic`). Copy the cue's `topic_key` and set `pin_nav` to a boolean (default true).
Choose the relevant entries from `blocks` below. There is no `spec` wrapper. Omit CSS, color and other visual style keys.

Optional `controls` define inputs. Optional `formulas` link scenarios to ledger IDs or declared `assumptions` (estimated amounts in minor currency units). Replace the sample estimate with verified evidence when available.

```json
{
  "slug": "demo", "title": {"zh": "方案", "en": "Options"},
  "controls": [{"key":"people","label":"People","default":1}],
  "assumptions": {"entry":{"label":"Entry estimate","amount_minor":500,"assumption":true}},
  "formulas": {"total":"entry * people"},
  "blocks": [
    {"type":"budget_calc","scenarios":[{"id":"a","label":"Entry","formula_ref":"total"}]},
    {"type":"spot_cards","cards":[{"id":"hall","name":"Hall","area":"West"}]},
    {"type":"comparison_table","columns":[{"key":"zone","label":"Area"}],"rows":[{"id":"a","label":"Hall","cells":{"zone":"West"}}]},
    {"type":"decision_matrix","criteria":[{"key":"ease","label":"Ease"}],"options":[{"id":"a","label":"Hall","scores":{"ease":4}}]},
    {"type":"evidence_graph"},
    {"type":"markdown_note","body":"Check access before booking."}
  ]
}
```
