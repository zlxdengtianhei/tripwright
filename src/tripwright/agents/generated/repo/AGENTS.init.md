<!-- 由 python -m tripwright.agents build 生成，源：src/tripwright/agents/templates/AGENTS.md.tmpl、src/tripwright/agents/core.yaml；不要手改 -->
<!-- 由 tripwright init 生成，源：src/tripwright/agents/templates/AGENTS.md.tmpl、src/tripwright/agents/core.yaml；不要手改，升级时覆盖 -->
# Trip repository for TripWright

This repository holds one person's trips, one folder per trip under `trips/`. Its files are the source of truth: what the travellers said, what applies, what was decided and which plan version is current. Long-term content (stable preferences, companions, standing rules, saved material) lives in `profile/`; when a new trip starts, the main agent asks in the conversation which of it still applies. Agents read in a fixed order and change records only through TripWright.

## Every user message

The main agent calls `turn` first and does these steps; the `tripwright-main` skill holds the full rules. Without the TripWright tools, step 1 runs `uvx --from ./tools/<wheel> tripwright --repo . first-part --text <message> --points <JSON>`; lookups go to the researcher.

1. Call `turn` first with the message, `scenario: "quick"` on the road, and each named thing in `points` (non-user turns pass `from_user: false`). While TripWright's tools are still connecting, retry every few seconds (up to about 30) before using the command line; never write about connections. Done when: `turn` returned.
2. Write the first message before any other tool, as `turn`'s `next` says: 1–5 action-first lines from `first_part`, `opening_material`, `consider` and common sense (stored times as “the plan stores X, not checked yet”; zero-archive ≤1 quick lookup ≤20 s). With background subagents: dispatch one background `tripwright-researcher` with `second_part.brief`, then end the reply with that message; look nothing up and do not wait. Never both headings in one. Tier 0 dispatches nobody. Done when: the first text answers the message's most urgent thing and came before any tool but turn.
3. The report wakes you: call `result(second_part.job_id)`; `must_include` holds the checked sentences part 2 carries. Without background subagents call it right after part 1 (what to look up, the heading), check, call it again. Do not call `turn` again. Fixed order: part 1 → background evidence → propose → verifier if plan changed → commit → part 2 (its own message). Done when: each actionable fact has a query result or an unchecked label, and no second turn was called.
4. Put what this message states in `turn`'s `record`, with its exact quote (`references/records.md`). Dispatch `flow.dispatch` (in that result, or `propose`'s): `tripwright-researcher` for facts/`verify_todo`, `tripwright-verifier` before commit on a changed draft; without subagents follow `state(view="role", role="single")`. Use `query(kind="saved")` first, then `propose`/`commit`, and report accepted `changelog` changes. Agent choices go in `changes.items` with basis `agent_inference`. Done when: each role `flow.dispatch` named was dispatched or its steps done, and the commit was accepted, or there was nothing to write.
5. Write `second_part_title` as part 2's heading. First sentence says what differs from part 1, or “Same as above, checked”; then give the rest (tier 2: 2–3-line summary + 5-element contract, no 12-line cap), with every line of `must_include` (`commit`'s `second_part` lists it too). Done when: the second heading and differences sentence are present.
6. Finish each reply; continue an unfinished second part after the user's next message or the researcher's report without calling `turn`. Done when: each reply is complete, and continuation needs no stored continuation state.

- Call `turn` first to record a message or ask on the road (`scenario="quick"`, list `points`); read-only uses `state`. Non-user turns pass `from_user: false`.
- Write the first message before any other tool but `turn` (action-first, condition before action, 24h HH:MM + tz, place name on its own line; use `first_part`, `opening_material`, `consider`; stored times as “the plan stores X, not checked yet”; never both headings in one). Query times/hours first; resolve `verify_todo` by closing deadline. Look each price up with a connected fare tool, openable page or `query(kind="links")`, never estimate; record it with `query(kind="web_evidence", type="fare")` and copy its `cite`. Quote repo hits by their `snippet` line, word for word, with its source, never a summary. Part 2 uses `second_part_title` (what differs first, or “Same as above, checked”) and every `must_include` line; skip `turn` to continue it.
- Record preferences, facts and decisions before saying they are remembered.
- Ask only `turn.ask` (≤2; `from_user: false` asks/answers nothing); copy calm factual `ask[].say` with default and “no reply needed”, never urge or re-ask. Only the user sets precedence between preferences; offer 2–3 options when they compete.
- Only the user's words in this message may change something they called a must.
- Always answer in the user's language, even when subagent reports use another language; translate service lines faithfully.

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
