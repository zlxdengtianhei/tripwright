"""The second message of an answer: what `turn` keeps back until the first one is out, and what the second must carry.

Kept back. A host reads a whole tool result before it writes. While `turn` said "write the first message before any other
tool" and, in the same result, listed what to look up and whom to dispatch, hosts looked it up first: in a measured set of
36 answers none had a first message within 60 seconds. So the host's `turn` holds only what the first message needs, and
`second_part` {job_id, brief}. An agent that works on until it is done shows the user nothing before its last text, whatever it
is told about order, so the first message has to be that last text: the main agent hands `brief` to one background researcher
and ends its reply with the first message. The researcher reads what to look up from `result(job_id)` and records each
finding with `web_evidence`; its report wakes the main agent, and the same call then hands back the recorded sentences.
A host without background agents makes both calls itself.

Must carry. The lookups' sentences are in the store before the second message is written, and hosts still left opening
hours and prices out of it. `must_include` lists them, with what was looked for and not read and why, in `commit`'s receipt
(the last result read before writing) and in `result(job_id)` once a lookup has been recorded.
"""
from __future__ import annotations

from tripwright import fares, gaps
from tripwright.evidence import uncounted
from tripwright.providers.pages import closure_notice
from tripwright.trip import aware

PREFIX = "CTX-"  # the ID is the turn's context: one per message, stored, and valid after a restart
# What only the second message needs. Everything else in a turn's result can shape the first one.
HELD = ("after_first_part", "second_part_title", "fares", "recall", "verify_todo", "offer", "flow")
LIMIT = 14  # lines of each list
QUOTE = 200  # characters of a page's sentence
FACTS = dict(zh=dict(closed="关闭", opening_hours="开放", price="票价", fare="价格"),
             en=dict(closed="Closed", opening_hours="Hours", price="Price", fare="Fare"))
ORDER = ("opening_hours", "price", "fare")
NOT_READ = dict(zh="：没核到（{reason}）", en=": not checked ({reason})")
REASONS = dict(zh={"it is a search snippet, not the page itself": "只在搜索摘要里看到，没读到原页",
                   "its quote was not found on the page": "服务没能在原页上核实这一句"},
               en={"its quote was not found on the page": "the service could not confirm this sentence on the page"})

HOW = dict(
    zh="第二段逐条写进 must_include：起止时刻和价格数字照抄，译成用户的语言，附来源；not_read 里的写“没核到”和原因，不推给用户自己查。",
    en="Part 2 carries every line of must_include (both clock times and the price as written, in the user's language, with the "
       "source); a line of not_read is said as not checked, with its reason, never handed to the user to look up.")
ASK_HOW = dict(zh="ask 里的在第二段末尾照 say 问一次，不写成“没核”。", en="Ask each `ask` once at the end of part 2, as `say` puts it; do not call it unchecked.")
ASSUMED_HOW = dict(zh="第一段问过、用户还没回的，照 assumed 排，第二段写明是按这个假设排的，不再问一遍。",
                   en="What the first message asked and nobody has answered yet is planned as `assumed` says; say so in part 2 without asking again.")
REPORTED = dict(
    zh="已经有核过的：还有子代理没回就先不发话；都回了，就照 must_include 写第二段（标题 second_part_title，先说和第一段的不同）。要改计划的先 propose、commit。",
    en="Some of it is checked. If a researcher is still out, write nothing yet; when all are back, write part 2 from must_include "
       "(heading second_part_title, what differs first). Propose and commit a plan change before it.")

THEN = dict(
    zh="读到的每条用 query(kind='web_evidence') 记下（照抄原句）。主代理自己查的：查完再调一次 result(同一个 job_id)，照它列的原句写第二段。",
    en="Record each fact read with query(kind='web_evidence'), its sentence copied. A main agent that looked it up itself then calls result "
       "with this job_id again and writes part 2 from the lines it lists.")
BRIEF = dict(
    zh="先调 TripWright 的 result(job_id='{job_id}')，拿这次要查的清单和查法；逐条查，读到的每条用 query(kind='web_evidence') 记下（照抄网页原句）。"
       "用户原话：“{text}”。回报每件事一行：结论、出处；没查到的写原因。不改计划，不替用户做决定。",
    en="First call TripWright's result(job_id='{job_id}') for what to look up and how; check each and record what you read with "
       "query(kind='web_evidence'), the page's sentence copied. The user's words: “{text}”. Report one line per fact: the finding and its source, or "
       "why it could not be read. Change no plan and decide nothing for the user.")


def brief(job_id: str, text: str, language: str) -> str:
    """The researcher's whole task: the main agent copies it and composes nothing."""
    return BRIEF["en" if language == "en" else "zh"].format(job_id=job_id, text=" ".join(text.split())[:600])


def is_second_part(job_id: str) -> bool:
    return str(job_id).startswith(PREFIX)


def held(response: dict) -> tuple[dict, dict]:
    """A turn's response as the host gets it, and what was kept back."""
    kept = {key: response[key] for key in HELD if response.get(key) is not None}
    if kept.get("flow"):  # whom to dispatch is `brief`; what is kept is the order of the steps after the report
        kept["flow"] = {key: value for key, value in kept["flow"].items() if key != "dispatch"}
    assumed = [ask["default"] for ask in response.get("ask") or [] if str(ask["id"]).startswith(gaps.KINDS)]
    return {key: value for key, value in response.items() if key not in HELD}, dict(kept, **(dict(assumed=assumed) if assumed else {}))


def _rank(row: dict) -> int:
    if closure_notice(row.get("quote")):
        return -1
    return ORDER.index(row["type"]) if row["type"] in ORDER else len(ORDER)


def _line(row: dict, names: dict[str, str], language: str, zone: str | None) -> str:
    """One fact as part 2 can carry it: which place and what, the finding, the page's own words, the source and time."""
    en = language == "en"
    kind = "closed" if closure_notice(row.get("quote")) else row["type"]
    head = (" " if en else "").join(filter(None, [names.get(row.get("place_id")), FACTS[language].get(kind)]))
    quote = " ".join(str(row.get("quote") or "").split())
    quote = quote if len(quote) <= QUOTE else quote[:QUOTE - 1] + "…"
    claim = "" if row.get("source_by") == "service_fetch" else " ".join(str(row.get("claim") or "").split())
    said = ("; " if en else "；").join(filter(None, [claim, f'as written: "{quote}"' if en else f"原句“{quote}”"]))
    return "".join([head, (": " if en else "：") if head else "", said, " " if en else "", fares.cite(row, language, zone)])


def visited(plan: dict | None) -> list[tuple[str, dict]]:
    """(day date, block) of every block of a plan that has a place."""
    return [(day["date"], block) for day in (plan or {}).get("days") or [] for option in day.get("plans") or []
            for track in option.get("tracks") or [] for block in track.get("blocks") or [] if block.get("place")]


def changed_places(before: dict | None, after: dict | None) -> set[str]:
    """The places of the blocks a new version adds or changes: what the answer about that version talks about."""
    known = [(date, block) for date, block in visited(before)]
    return {block["place"] for date, block in visited(after) if (date, block) not in known}


def findings(store, owner: str, plan: dict | None, *, since: str, at: str, places: set[str] = frozenset(),
             page_checks: list[dict] = (), language: str = "zh") -> dict:
    """{must_include, not_read}: every web fact recorded since `since` (this message's lookups) and every current one of
    `places`; then what was looked for and not read, with the reason. A closure first, then hours and prices."""
    names = {place["id"]: place.get("name") or place["id"] for place in (plan or {}).get("places") or []}
    zone, start, moment = (plan or {}).get("timezone"), aware(since).replace(microsecond=0), aware(at)
    rows: dict[tuple, dict] = {}
    for row in store.where("evidence", owner, "kind", ["web"]):
        if (row.get("type") and not row.get("synthetic") and not row.get("stale") and row.get("valid_until") and aware(row["valid_until"]) > moment
                and (aware(row["fetched_at"]) >= start or row.get("place_id") in places)):
            key = (row["type"], row.get("url"), row.get("quote"))
            if key not in rows or row.get("place_id") and not rows[key].get("place_id"):  # one sentence recorded twice: the one bound to its place
                rows[key] = row
    ordered = sorted(rows.values(), key=lambda row: (_rank(row), row["fetched_at"]))
    checked = [row for row in ordered if uncounted(row) is None]
    read = {(row["type"], row.get("url")) for row in checked}
    unread = [_line(row, names, language, zone) + NOT_READ[language].format(reason=REASONS[language].get(uncounted(row), uncounted(row)))
              for row in ordered if uncounted(row) and (row["type"], row.get("url")) not in read]
    have = {("price" if row["type"] == "fare" else row["type"], row.get("place_id")) for row in checked}
    for note in {(note["fact"], (note.get("target") or {}).get("place_id")): note for note in page_checks if note.get("status") == "unavailable"}.values():
        place = (note.get("target") or {}).get("place_id")
        if place in names and (note["fact"], place) not in have:
            unread.append((" " if language == "en" else "").join([names[place], FACTS[language].get(note["fact"], note["fact"])])
                          + NOT_READ[language].format(reason=note.get("reason")))
    return dict(must_include=[_line(row, names, language, zone) for row in checked][:LIMIT], not_read=unread[:LIMIT])


def receipt(found: dict, asks: list[dict], assumed: list[str], language: str) -> dict | None:
    """What the second message has to carry, with how; None when there is nothing."""
    kept = {key: value for key, value in found.items() if value}
    if not (kept or asks or assumed):
        return None
    how = (" " if language == "en" else "").join(filter(None, [
        kept and HOW[language], asks and ASK_HOW[language], assumed and ASSUMED_HOW[language]]))
    return dict(how=how, **kept, **(dict(ask=asks) if asks else {}), **(dict(assumed=assumed) if assumed else {}))
