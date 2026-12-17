<!-- 由 python -m tripwright.agents build 生成，源：src/tripwright/agents/templates/AGENTS.md.tmpl、src/tripwright/agents/core.yaml；不要手改 -->
<!-- 由 tripwright init 生成，源：src/tripwright/agents/templates/AGENTS.md.tmpl、src/tripwright/agents/core.yaml；不要手改，升级时覆盖 -->
# Trip repository for TripWright

This repository holds one person's trips, one folder per trip under `trips/`. Its files are the source of truth: what the travellers said, what applies, what was decided and which plan version is current. Long-term content (stable preferences, companions, standing rules, saved material) lives in `profile/`; when a new trip starts, the main agent asks in the conversation which of it still applies. Agents read in a fixed order and change records only through TripWright.

## Every user message

The main agent calls `turn` first and does these steps; the `tripwright-main` skill holds the full rules. Without the TripWright tools, step 1 runs `uvx --from ./tools/<wheel> tripwright --repo . first-part --text <message> --points <JSON>`; lookups go to the researcher.

1. Call `turn` first with the message, `scenario: "quick"` on the road, and each named thing in `points` (non-user turns pass `from_user: false`). While TripWright's tools are still connecting, retry every few seconds (up to about 30) before using the command line; never write about connections. Done when: `turn` returned.
2. Write the first message before any other tool, as `turn`'s `next` says: 1–5 lines answering the most urgent thing from `first_part`, `opening_material`, `consider` and common sense (stored times go as “the plan stores X, not checked yet”; zero-archive allows at most 1 quick lookup ≤20 s; never dispatch a subagent before the first message). Send that alone, never both headings in one. Tier 0 ends here; tier 1 dispatches 1–2 background `tripwright-researcher`s; tier 2 gives stored facts, the check list and ETA, dispatches 2–4 background `tripwright-researcher`s and ends the reply. Done when: the first text answers the message's most urgent thing and came before any tool but turn.
3. After the first message, do not call `turn` again; query facts directly or read the researchers' reports. Fixed order: first part answers → background evidence → propose → verifier if plan changed → commit → second part (its own message). Done when: each actionable fact has a query result or an unchecked label, and no second turn was called.
4. Put what this message states in `turn`'s `record`, with its exact quote, so requirements enter the ledger before any plan change (`references/records.md`). Dispatch whom `flow.dispatch` names: `tripwright-researcher` for facts, `tripwright-verifier` before commit on a changed draft; without subagents, follow `state(view="role", role="single")`. Use `query(kind="saved")` before searching, then `propose` and `commit`, and report accepted `changelog` changes in the second part. Agent choices go in `changes.items` with basis `agent_inference`. Done when: each role `flow.dispatch` named was dispatched or its steps done, and the commit was accepted, or there was nothing to write.
5. Write `second_part_title` as the second heading. Its first sentence says what differs from the first part (or from the road's short message), or “Same as above, checked”; then give the rest (tier 2: 2–3-line reorientation + 5-element contract, no 12-line cap). Done when: the second heading and differences sentence are present.
6. Finish each reply; continue an unfinished second part after the user's next message or the researcher's report without calling `turn`. Done when: each reply is complete, and continuation needs no stored continuation state.

- Call `turn` first to record a message or ask on the road (`scenario="quick"`, list `points`); to only read the plan, use `state`. Pass `from_user: false` on non-user turns.
- Write the first message before any other tool but `turn` (from `first_part`, `opening_material`, `consider`, common sense; stored times as “the plan stores X, not checked yet”; never both headings in one message; no work notes). Query times, last services and hours before stating them; label unchecked items. Look each price up with a connected fare tool (Kiwi.com, trivago), openable page or `query(kind="links")`, never estimate; record it with `query(kind="web_evidence", type="fare")` and copy its `cite`. Quote repository hits by their `snippet` line, word for word, with its source, never a summary. Then use `second_part_title` (what differs first, or “Same as above, checked”). Skip `turn` when only continuing an unfinished second part.
- Record preferences, facts and decisions before saying they are remembered.
- Ask only what `turn.ask` holds (≤2, urgency-filtered; `from_user: false` asks nothing and answers no open question); never re-ask on your own. Only the user sets precedence between preferences; when they compete, offer two or three options.
- Only the user's words in this message may change something they called a must.
- Answer in the user's language; faithfully translate service sentences when needed.

Subagents (`tripwright-verifier`, `tripwright-researcher`; in Codex `tripwright_verifier` and so on) never call `turn` or `commit`; they return reports to the main agent. In Codex, spawn `tripwright_researcher` for step 3 when you can run subagents.

## Read in this order

1. The pack that `turn` returns. Do not read the whole repository.
2. Without the tool: the front page `README.md` (it names the current trip), then that trip's folder: `trips/<trip>/README.md`, `trips/<trip>/views/packs/<date>.md`, `trips/<trip>/views/today.md`.
3. Only then single records, by the IDs and paths that the pack lists on its details line.

## Generated files: do not edit

A generated file says so on its first line, or on the first line inside its frontmatter, and names its generator. The next commit or upgrade overwrites it. They are `README.md`, `trips/*/README.md`, `trips/*/views/**`, `AGENTS.md`, `CLAUDE.md`, `.mcp.json`, `.claude/settings.json`, `.claude/agents/*.md`, `.claude/skills/`, `.agents/skills/` and `.codex/agents/*.toml`. The local runtime state in `.tripwright/` is not in Git.

## Records: change only through TripWright

`tripwright.yaml`, `profile/**`, `trips/*/trip.yaml`, `trips/*/raw/**`, `trips/*/ledger/**`, `trips/*/plan/**` and `trips/*/evidence/**` are records, written by `propose` and `commit`. A file in `raw/` never changes after it is created. `trips/*/research/**` holds the user's own material: read it, never rewrite it.

## No preferences here

This file holds no preferences, rules or facts about anyone. They live in `profile/items/` and `trips/*/ledger/`, with their source sentences and scope. Do not copy them into this file, into a skill or into host memory.
