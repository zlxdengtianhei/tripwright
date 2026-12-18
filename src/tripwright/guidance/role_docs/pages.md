# TripWright Dynamic Page & Canvas Authoring Guide (On-Demand Role Reference)

1. Declare interactive modules (`budget`) and personalized topic pages (`topic`) through `propose(canvases=[...])` so plan updates and page changes commit and undo in the same version transaction.
2. Reference verified ledger prices via `fare_id` or inline `:fare[fare_id]` tokens; never hardcode unverified numeric amounts in formulas or prose unless explicitly marked as an assumption.
3. Keep user-facing pages focused on conclusions, interactive calculators, and requirement-to-evidence traceability — omit internal AI price-comparison drafts and reasoning scratchpads.
4. Reuse existing slugs when updating a topic page instead of spawning duplicate standalone pages.
