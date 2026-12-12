<!-- 由 python -m tripwright.agents build 生成，源：src/tripwright/agents/templates/AGENTS.md.tmpl、src/tripwright/agents/core.yaml；不要手改 -->
<!-- 由 tripwright init 生成，源：src/tripwright/agents/templates/AGENTS.md.tmpl、src/tripwright/agents/core.yaml；不要手改，升级时覆盖 -->
# Trip repository for TripWright

This repository holds one person's trips, one folder per trip under `trips/`. Its files are the source of truth: what the travellers said, what applies, what was decided and which plan version is current. Long-term content (stable preferences, companions, standing rules, saved material) lives in `profile/`; when a new trip starts, the main agent asks in the conversation which of it still applies. Agents read in a fixed order and change records only through TripWright.

## Every user message

The main agent calls `turn` first and does these steps; the `tripwright-main` skill holds the full rules. Without the TripWright tools, step 1 runs `uvx --from ./tools/<wheel> tripwright --repo . first-part --text <message> --points <JSON>`; lookups go to the researcher.

1. Call `turn` first with the message, `scenario: "quick"` on the road, and each named thing in `points`. While TripWright's tools are still connecting, retry every few seconds (up to about 30) before using the command line; never write about connections. Done when: `turn` returned.
2. Write the first message before any other tool, as `turn`'s `next` says: one to five lines that answer the most urgent thing the message asks, from `first_part`, `opening_material`, the preferences in `consider` and common sense (stored times go as “the plan stores X, not checked yet”). Send that alone: the second part is its own message, never both headings in one. Then go on without waiting for the user; if you can dispatch a background `tripwright-researcher`, dispatch it to check the facts. Done when: the first text answers the message's most urgent thing and came before any tool but turn.
3. After the first message, do not call `turn` again; query every fact directly. Write the second part as its own message; when the reply ended after the first message, write it after the user's next message or the researcher's report. Done when: each actionable fact has a query result or an unchecked label, and no second turn was called.
4. Give the walk or the answer in the conversation before `propose` and `commit`; they and the page update come after the answer. Put what this message states in `turn`'s `record`, with its exact quote, so the requirements are in the ledger before any plan change; link them (`depends_on` and the relations) as `references/records.md` says. Dispatch whom `flow.dispatch` names: facts to `tripwright-researcher`, a changed plan draft to `tripwright-verifier` before commit; without subagents, do the roles in turn as `state(view="role", role="single")` orders them. Use `query(kind="saved")` before searching, then use `propose` and `commit` for plan changes. Say what the accepted commit changed from its `changelog` right after it. Put choices the agent made in `changes.items` with basis `agent_inference`. Done when: each role `flow.dispatch` named was dispatched or its steps done, and the commit was accepted, or there was nothing to write.
5. Write `second_part_title` as the second heading. Its first sentence says what differs from the first part (or from the road's short message), or “Same as above, checked”; then give the rest. Done when: the second heading and differences sentence are present.
6. Finish each reply; continue an unfinished second part after the user's next message or the researcher's report without calling `turn`. Done when: each reply is complete, and continuation needs no stored continuation state.

- Call `turn` first to record a message or ask on the road (`scenario="quick"`, list `points`); to only read the plan, use `state`.
- Write the first message before any other tool but `turn`: one to five lines that answer the most urgent thing, from `first_part`, `opening_material`, `consider` and common sense (times go as “the plan stores X, not checked yet”), and never both headings in one message — the second part is its own message; give the walk or the answer before `propose`/`commit`, and the save and the page follow the answer. Every message to the user is the answer itself, never a work note such as “I'll record your message”. Query times, last services and opening hours before presenting them as facts; use the returned sentences and windows, and label anything unchecked. Look each price up with a connected fare tool (Kiwi.com for flights, trivago for rooms), a results page you can open, or `query(kind="links")`, never estimate; before quoting it, record it with `query(kind="web_evidence", type="fare")` and copy its `cite` after it. Quote what the repository stored by the hit's `snippet` line, word for word, with its source, never a summary. Then use `second_part_title`; its first sentence says what differs, or “Same as above, checked”. If a message only continues an unfinished second part, skip `turn` and query directly.
- Record a user's preferences, facts and decisions before saying they are remembered.
- Only the user sets precedence between preferences; when they compete, offer two or three options.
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
