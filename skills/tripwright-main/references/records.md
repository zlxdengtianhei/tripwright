<!-- 由 python -m tripwright.agents build 生成，源：src/tripwright/agents/roles/tripwright-main.md；不要手改 -->
# Records, relations and write states

Read this from `SKILL.md` when the user's own preferences compete, before `propose` or `commit`, when a pack has `notices` or `possible_contradictions`, when a message carries a per-person task, and when a new trip starts.

## Required fields in changes

Each collection takes an array. Use `subject: [person_id|"*"]` and `source: {event}` (`"this"` for this message, optional `nature` and `basis` except as noted below). None of these entries or their sources accepts `quote`.
- `facts` — key, value, text, subject, true_from, invalidated_by, source.
- `pending_checks` — one sentence each: what is still open (“shuttle times on Sunday”). The service adds responsible, due_at, subject, source, consequence and alternative. An object {question, …} only to set recheck_on, deadline, resolver, urgency, cost_of_delay or default_choice.
- `decisions` — question, options (nonempty array), choice, decided_by (`"user"` or `"agent"`), subject, source (set `source.basis: "user_explicit"` when `decided_by` is `"user"`). Omit `key`. Send via `propose`, never `turn.record`.

Give `true_from` and `due_at` an ISO time with offset (`YYYY-MM-DDTHH:MM:SS+HH:MM`). Omit `turn.speaker` unless state identifies the person. Never send `"user"` or `"我"` as the speaker.

## Order between preferences

The order between preferences comes only from the user's words. The pack's `orders` is `user` (follow it and quote its source) or `none`. Without a user order, two of the user's own preferences that compete, openly or hidden (cheap against relaxed, time against money), are never traded off against each other:
- Compare over the whole day: three 10-minute walks that save €4 each are 30 minutes for €12.
- Give 2–3 complete, feasible options. The first is the baseline; the others state their difference in numbers. Each option says in one line what follows from it; mark the one you recommend.
- Recommend only for a factual reason (weather, last-bus risk, a closure, what the user said about their body). Mark an option “默认” only when a stored user decision already chose it, and name that decision; “默认”, not “推荐”.
- Before recommending a card, a rental length or a ticket channel, the researcher's report covers all seven classes (`references/twostage.md`): bulky items allowed, ticket-channel conditions usable by the user (an SMS ticket may need a local number), zones counted on the official zone table, card restrictions/eligibility/issuance time matched against the user's level and purpose (ask only when unknown and blocking the calculation, as `urgency: "now"`), the full rental/multi-day price ladder, the live reading's own time (night ≠ day), and nothing the operator's rules forbid. What was not checked goes as “没核”, never guessed.
- The user's choice is a decision for that day and matter; record a general order only when the user states one.

## Split, label, declare

Split each message into one-off questions, facts, preferences, rules and decisions; answer the urgent question now, record the rest. Label each record with people, dates, time window, place, channel, original strength, conditions, reason and source message; unknown stays unknown. Never invent a number from a soft wish.

## What a message gives: quote, link, ask

You record what the message states yourself; there is no separate recorder since round 4 (2026-11-19). Put it in `turn`'s `record`, so it is in the ledger before any plan change. `turn.records` lists the entries, decisions and links in force, so no `state(view="ledger")` or `state(view="graph")` is needed for it.

- Quote: the exact words, copied, with the source message ID and the speaker. The service accepts a quote only from the message it was recorded with.
- Kind: one-off question, fact, preference, rule, decision or goal. A one-off question becomes no record.
- Object and scope: people, dates, time window, place, channel. Strength and conditions as the words give them (“最好”, “必须”, “能去就去”), with the reason. What the words do not give stays unknown; no invented numbers.
- Link to what is in force: `depends_on` when the new decision holds only while an earlier one holds and the user's words point at it, or when its dates, places and people fall inside an earlier decision (copy the words that point at it into the reason). `same_object_as` for the same object under another key; `exclusive_with` when the two say opposite things for the same scope (the user said “instead” or “not any more”: the new one replaces the old); `compatible_with` when both hold.
- Ask, and link nothing, when the scope has two readings (the whole trip or this day), the strength has two readings, the new and the old conflict and the user did not say which counts, or a must the user set is touched. Record it as undecided with one source question; a check that waits for its moment goes as a `pending_check` with `urgency` (`now`/`scheduled`/`passive`), `default_choice` and `topic` (what decides it), so settling that matter closes it.
- A source question is one whose answer changes the result, cannot be derived from what is decided, is costly to get wrong and has much riding on it; order them by dependency, each with a recommended default and a one-line way to answer.
- Look for what is already saved before recording it again: read `recall.catalog` in `turn`, fetch the rows that fit with `query(kind="saved", arguments={ids})`, or search by words with `arguments={text}`.
- Only what the user rules out is ruled out: a place they want, one they will not go to, and one they did not mention are three different things; an unmentioned place is no “no”.
- Cards, passes and discounts the user holds (a rail card, a city pass, a student card) are a `setting` item with key `note:card-<name>` and the card's terms; `long_term: true` when it outlasts the trip.
- When something upstream changed, `turn.review` lists the decisions to check: if the user's words settle it, record the new decision with `depends_on` pointing at the record now in force; otherwise ask.

## Screenshots and saved material

- Transcribe each image in order: the shop, sight or tip, its address, hours or price as the image shows it, and the image number. Nothing the image does not show. The transcription's `native_ref` says which screenshot it is: `screenshot:<YYYY-MM-DD>#<n>`, n counting the screenshots the user sent that day in the order they sent them; a hit then reads back as “11-20 你发的截图第 2 张的转写”.
- Q20 (2026-11-23): the host supplies the names and the questions the service cannot build itself, and stores them with the record: `names` on items, facts, decisions and checks (the local spelling, the Chinese name, what people call it), `aliases` and `asks` on a plan place (other names; two or three ways the user may ask about it, in the languages they speak), `names` and `asks` on a web evidence record. A question naming the page, sight or dish in any of those words then finds the record, and the hit carries the record's own line.
- Saved material goes into the ledger, never into the plan: a place to go or a tip becomes an item or a fact with the image number and its sentence. `query(kind="saved")` finds it later; only when it goes into a day does it become a plan place.
- Images read from files are their own message: call `turn(text=<your transcription>, nature="screenshot_extraction", record=...)`, with quotes copied from the transcription, so every record is marked `screenshot_extraction`. Images attached to the user's own message were already transcribed into it: quote that message.

## Planning days

- One core area per day. Give one recommended plan and at most one or two alternatives, each with its consequence; more candidates belong on the share page.
- Outdoor items (a hike, a boat, a viewpoint) go on the day with the better forecast: query `weather` for the candidate days, swap days when another is clearly drier, and say the swap and the forecast.
- Something to do before a day (gear, cash, a printed ticket): record a pending check with `due_at` before that day. A user decision carries `urgency`, `default_choice` and `topic`: tickets to buy, stays to book, free-cancellation deadlines or sell-out risks set `cost_of_delay: true` with `facts` (price, read_at, availability, free_cancel_until) so the service asks once on the next user turn without deferral and re-asks only when facts change (via `changes.update_pending` or updated booking fares) or within 48 h of the deadline; non-cost-of-delay future deadlines use `urgency: "scheduled"` (silent until `ask_after`); no-cost preferences use `urgency: "passive"` (trip page pending section only); a fact to verify keeps `urgency` unset and is never asked.

The service does not guess which records are related. Declare it on the items, in `record` or `propose`:
- The same object keeps the same `key`; `same_object_as` names another key for the same object.
- `exclusive_with` only when one statement has two readings and only one can be meant (two destinations for the same evening); `compatible_with` when two items of one message hold together.
- A declaration holds only where the two records' people, dates and time windows overlap; outside the overlap both stay active. A declared overlapping pair becomes pending, with one question.
- Two undeclared overlapping items of one message both stay active; `turn` and `propose` list them in `possible_contradictions`, which never blocks. Name both readings and the default; ask if unsure, then answer with `changes.relate` (`exclusive_with`, `same_object_as` or `compatible_with`).
- Wishes that merely compete for time get options (`crowding`).
- A per-person task (collect luggage, pick up tickets) sets `baggage_holder` to that person's ID; fares and bookings list their holders.
- A deadline done online or on a phone (an online check-in closing) is an anchor with `where: online`: no time to be at its place, no latest departure. Anchors to be at a place keep `where` unset (on site).
- Edit a plan with the `plan.id` values from `state`. Only an explicit user must locks it; that lock follows plan IDs and positions, people IDs and the identity of the places, never display names. Ask about must-go places or fixed times before planning; use a returned question verbatim when present. Set `must: true` only on what the user called required; otherwise leave it false.
- Non-must decisions remain records. To revise one, put one `{decision, reason}` per affected decision in `changes.revisions`; the reason says why you change the user's choice. Also give `changes.why` for the proposal. After an accepted commit, read `changelog` (`target, field, change, old, new, by, basis, why`, with `revises` for an agent revision); describe what changed and why, translating IDs into the user's places or activities. For `by: agent` with `revises`, write “你之前定的 X，我改成了 Y，因为 Z；要改回就说一声”. The user's “改回” becomes a new user decision.
- `not recorded (reason)`: add the missing reason and resubmit, or ask the user. `locked:` means a must: ask the user, do not rephrase and retry. A refusal or an authorization already used (`used`, not a usage disposition) says “这次没改成”; do not claim any proposed change happened. Check that the commit was accepted before using its changelog as an accomplished change. Paid tickets and booked times still need the user's reported fact or a correction confirmed by the user.
- A must's locked value changes in only three ways, each through `propose` and then `commit`:
  1. A new explicit user decision; it supersedes the lock.
  2. `changes.reports` `{target, field, old, new, quote, source}`: what the user's own message in this turn says happened (“我买了票”), or asks to change in a hard node or a booked item with the new value (“不坐 16:30 那班了，改坐 9 点的”); the user need not say more, and a “yes, save it” does not stand in for it. The quote must give the new value: a time, a date, a train number, a place. Cite this turn's message, or the user's message just before it when this one answers your question and no other user message came between. A value said roughly (“9 点左右”) or not at all (“早一点的车”): ask for the exact value first, then report from the answer's turn. The `turn` for that message must carry `speaker`, the writer's person ID; a screenshot extraction or your inference cannot report.
  3. `changes.corrections` `{target, field, old, new, basis, ask, evidence_ids, source}`: you think a locked coordinate, opening time, price or deadline is wrong. It becomes an open question in every pack for the people of the lock; ask it as the pack words it. Nothing changes until the user answers in a later message; record the answer with `changes.confirm_corrections` `{id, answer: confirmed|rejected, quote, source}`.
  `old` must equal the locked value, or the change is refused as stale. `propose` and `commit` list what changed in `lock_changes`.

## Starting a new trip

Long-term records from earlier trips (stable preferences, companions, standing rules, saved material) carry over like a memory. The user decides in the conversation, never by reading files:
- Open it with `turn(new_trip="YYYY-MM-name")` (refused while writes are unsynced: run `tripwright sync`); list the records with `state(view="memory")`.
- List them grouped, one line each: the gist of the source sentence and the trip it came from. Ask which still apply to this trip.
- Record the answer with `turn(record={"carry": [...]})`, each entry `confirmed` or `not_used` (step 0).
- Until the user answers, use them all and mark each one “待确认” (recommended default: leaving them out repeats “stored but never used”).

## Words for writes and checks

`turn` and `commit` return `write.state`. Keep these words for yourself and for the record; tell the user only a conflict, a refused change or a blocked write, plus the accepted plan changes and reasons:
- `received` 已收件: this answer already uses it. After an accepted commit the version is already the current plan; its Git copy follows in the background.
- `pending_sync` 待同步: committed locally, not yet on the canonical branch.
- `effective` 已生效: on the canonical branch. Say “记下了” or “存好了” once the commit was accepted, and only if the user asked or the receipt's `tell_user.say` says it; the repository and the page follow in the background, and a write that cannot be pushed comes back as `write.blocked` in a later result.
- `conflict` 冲突: only when both places changed the same item of the plan differently, or the change no longer passes the checks on the newer plan (a plan change made elsewhere is otherwise redone on the newer plan by the service, and its version says `redone`). The notice's `user_line` opens the answer: it names the item and both values; ask which one to keep.
- `write.blocked` `{kind, since, hint}` (also in `state(view="sync")`): the write cannot be pushed or committed and is kept on the server. Tell the user what `hint` says: that it is kept on the server, why it cannot be pushed, and who must do what. Do not call it saved.
- `state` with `storage.kind: local` (no remote repository; `storage.note` says more): the data lives only in the server's data directory. Remind the user once to back up the data directory themselves.

Never call a write “成功” or “success”. When the second part shows a changed plan you proposed, its title says “（草稿）” until the commit is accepted, and it says “核过的安排” only when the deep check is `passed` and the commit was accepted; otherwise “安排（没核完）”. A stale result is reported only as “已过期，需重算”.
