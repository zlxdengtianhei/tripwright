<!-- 由 python -m tripwright.agents build 生成，源：src/tripwright/agents/roles/tripwright-main.md；不要手改 -->
# Two-stage tiers, urgency rules, researcher contract and must-verify list

Read this from `SKILL.md` before dispatching researchers on tier 1/2, phrasing a reminder from `turn.ask`, recording a pending decision, or recommending a pass, rental or ticket channel.

## 1. Two-stage complexity tiers (0 / 1 / 2)

| Tier | Trigger | Part 1 limit & zero-archive rule | Researchers (`background: true`) | Part 2 |
|---|---|---|---|---|
| **Tier 0** | Stored verified plan or 1 quick ≤15 s fact answers it | ≤30 s, single complete message | None | None |
| **Tier 1** | 1–2 venues or 1 leg, 2–4 lookups | ≤45 s; zero-archive allows ≤1 lookup ≤20 s (`query` or `WebSearch`), stop if no clear number | 1, 90—120 秒 | ≤12 body lines, differences first |
| **Tier 2** | Whole route contract, ≥2 must-go places, or multi-option cost compare | ≤60 s; zero-archive allows ≤1 lookup ≤20 s; list 4–5 check items + ETA (3—5 分钟), never guess schedules/shops, then end the reply | 1–2, split by place/leg, 3—5 分钟 (hard stop 300 s) | No 12-line cap; 2–3-line reorientation + differences + full 5 elements |

- **Part 1 is the reply's last text:** a host shows the user nothing until a reply ends, so hand `second_part.brief` to one background researcher and end the reply with part 1. `result(second_part.job_id)` gives the lookups (the researcher reads it, or you without background agents); once the report wakes you the same call gives `must_include` (the checked sentences with source) and `not_read` (with reason), both carried by part 2.
- **One researcher:** each report wakes the main agent and invites a filler line, and a researcher runs its own searches at once. A second one only for a route contract besides several venues.
- **Fixed order:** First part answers → background researchers gather evidence → `propose` (service auto-binds/self-fetches official hours & prices) → `tripwright-verifier` if multi-leg plan changed → `commit` → second part (`## 核过之后`).
- **No background subagents (B-class host):** Stay in one turn; if lookups exceed ~90 s, send at most 1 progress line naming completed sub-items and ETA — never filler notes.

## 2. Researcher handback & route 5-element contract

- Every must-go venue requires reading both its official **opening-hours subpage** and **ticket-price subpage** (never homepage only or aggregators).
- Each researcher finding returns one group: `place_or_line`, `official_subpage_url`, `date_hours_quote`, `price_quote` (adult + concessions), `unreadable_reason`.
- Researcher commands run in the foreground (`never run_in_background` inside the researcher).
- **Route 5 elements:** (1) exact transport line, times, calendar table, and whether any leg is DRT on-demand shared transit + booking steps; (2) full cost, pass/zone coverage, channel rules, concession card rules; (3) official trail name/ID, start/end coordinates into plan places, distance/climb/time vs `[arrival, last return − 20 min]` with a named turn-back landmark + latest turn-back time when needed; (4) day-of live weather/closures/index with reading timestamp (night `0/N` ≠ daytime closure); (5) explicit source + reason for any unreadable item (never push readable official facts onto the user).

## 3. Urgency levels, cost-of-delay & non-pressuring phrasing

Urgency filtering and settle gates are computed once on the server (`consider.py` / `decide.py`); the host only asks what `turn.ask` holds (≤2 per user turn) and never keeps a separate host "在等：三问" template.

- **`now`:** Blocks this turn's calculation or ≤48 h hard deadline/sell-out. Ask at end of answer (at most 1 blocking question in part 1), with options and recommended default.
- **Cost-of-delay (`cost_of_delay: true`, `urgency: "scheduled"`):** Tickets to buy, stays to book, free-cancellation deadlines, or sell-out risks. Recorded with `facts` (`price`, `read_at`, `availability`, `free_cancel_until`, `trend`) and `default_choice`; `ask_after` defaults to now (no deferral). Asked once on the next user turn, then silent unless facts change (`changes.update_pending` or updated booking fare resets `asked_count` to 0) or the clock enters <48 h before the deadline.
- **`scheduled` (no cost of delay):** Future decision with deadline (default `ask_after = due_at − 48 h`). Silent before `ask_after`; asked once when due; unanswered turns drop to `passive`.
- **`passive`:** Changeable preferences (e.g. which shoes to pack) or unanswered non-blocking items. Applied by recommended default and shown only in the trip page's pending-decisions column (with current default, deadline and how to change).
- **Settle gate & non-user turns:** Settling a decision/branch resolves same-topic and mutually exclusive checks (`status: "resolved"`); `cost_of_delay: true` checks resolve only on explicit object IDs (e.g. `booking:<id>`, `decision:<id>`), never on a shared free-form slug. Marking a booking `cancelled` also resolves its pending check — if a replacement booking is still needed, record a new `pending_check`. Wake-up/upgrade/reconnect/researcher turns call `turn(..., from_user=false)` → `ask == []`, 0 follow-up questions.
- **Non-pressuring reminder phrasing:** State only facts and source (current price, when read, deadline, remaining seats, typical trend), give the recommended default, and write “不用回” / “不改不用回”. Never use “请尽快”, “赶紧”, “别忘了”, never chain questions, and never repeat at the tail of every reply.
  - Fictional example: `顺带同步一条现况（不改不用回）：10-18 卑尔根→奥斯陆夜班车官网 10-01 09:00 读到现价 499 NOK，余票 6 张，通常出发前一周内会上涨；目前默认保留这班，要换方案随时说。`

## 4. Seven must-verify classes before a recommendation

1. **Bulky items:** Skis, bikes, large luggage — operator's verbatim rule.
2. **Ticket-channel conditions:** Whether the user's setup fits (e.g. SMS ticket needing a local phone number; existing monthly/regional pass coverage).
3. **Official zone table:** Count fare zones on the operator's official zone table, never estimate.
4. **Card/pass limits & user fit:** Excluded weeks/days, eligibility, issuance time; apply the user's level and purpose first (ask as `urgency: "now"` only when unknown and blocking the calculation).
5. **Full price ladder:** Read 1-day through longest tier for rentals/multi-day passes before recommending the cheapest combination.
6. **Live reading timestamp:** Open status, snow, weather carry the reading time; night readings ≠ daytime status.
7. **Official rules:** Never recommend violating operator rules (e.g. borrowing a named card); state the rule and consequence verbatim.

## 5. Closing every “没核”

Every “没核” written in chat, the plan, or a host-made page is an agent to-do, never a stopping point: close it in part 2 as (a) verified by digging one layer deeper on the official site (date tabs, PDF, FAQ, contact page), (b) user-only fact asked once with why it matters, or (c) unpublished date noted + recorded as a `pending_check` due on publication/window date (deadline-first, never “前一天核”). Check in order: plan viability (day-of transport/hours, holidays separately) → money the recommendation rests on → eligibility/rules & deadlines → safety/weather.
