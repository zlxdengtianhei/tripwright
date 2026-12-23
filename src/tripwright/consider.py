"""What a turn puts in front of the agent before it answers (M1; R-79, R-80; D-61 six; D-63 four).

`build` lists, for one question, the memory the answer must weigh: the user's preferences and rules, decisions (with
whether they are a must), people, where they want to go, and this trip's sources and notes. Each entry has its ID, one
sentence, where it comes from and whether it is `stable` (改动要用户本轮明说) or `changing` (可改，留记录，回答里说出改了什么).
The ledger records come from the turn's constraint pack (packs.py), so the people, window and place it narrows to are
the ones this list narrows to; the plan gives people, the destination and places; `sources` gives the rest.

`sources` merges this trip's sources and notes: this trip's `setting` entries, then long-term ones (said as lasting, or
imported from the profile and not refused), then the product's region table (render/regions.yaml). The kinds, their
default stability, how many entries each scenario lists and the language names are data (consider.yaml); a user's
`stability:<kind>` setting overrides a kind's default.

`asks` gives what the answer must ask (R-58 must-go places; R-67 real-time data, with the setup guide; once, the save mode), `defaults` what
the next message settles when the user did not answer (no must-go places; no real-time source; the deployment's save
mode), and `offer` the one line that offers to draft a question for someone on site (D-61 four) with the drafting spec.
"""
from __future__ import annotations

from functools import cache
from importlib.resources import files
import re

import yaml

from tripwright.providers import sources as transit_sources

SETTING = "setting"
# Whose an entry is (METHOD 2.9, S5): the bases of the user's layer (said, set or confirmed by the user); every other
# basis is the agent's. An agent's entry that meets a user's on the same object names it under CONFLICTS_USER.
USER_LAYER = ("user_explicit", "direction_set")
CONFLICTS_USER = "conflicts_with_user"
SCENARIOS = ("plan", "replan", "compare", "requirements")  # the scenarios that plan, so ask about must-go and sources
# What the agent does when the user says yes to the real-time question (R-07): the next step it can take itself.
REALTIME_THEN = ("If the user wants one: look for this region's open GTFS-RT feed as the guide's section 1 says (transitous.org/sources, "
                 "Mobility Database, the country's national access point) and tell the user what you found, with its licence and "
                 "whether it needs a key. If there is one, record source:realtime with on: true and which: the feed, and give the "
                 "setup of the guide's sections 3 to 5 with its addresses, to run where the service runs (a coding agent can run "
                 "them; a key or contract is the user's). If there is none, say so plainly and keep the timetable.")
WORDS = {
    "zh": dict(more="另有 {n} 条没列，state(view='memory') 可看；单条的原话与来源用 explain(record_id)。", must="必须", inferred="推断", pending="长期条目待确认，没答前照用",
               next="回答前先逐条看 consider 里的 {n} 条：用到哪条、权衡掉哪条（为什么），回答里说清；标“必须”的不能动，要动先问用户；"
                    "定了基本不变的（stable）只按用户本轮的话改。",
               ask_next="ask 里的问题照问。", ask_urgent="第一条末尾照 ask 里的 say 问（选项和默认一起给），别的都不问；没回之前按它的默认往下排。", people="{id}：{name}", destination="{areas}（{start}—{end}）",
               priority={"must": "必去（计划里标的）", "recommended": "推荐"},
               must_go="有没有必须要去的地方或必须守的时间？没提就当没有。",
               realtime="{regions}没接实时交通源：班次只能按时刻表给，晚点和停运要到当地 App 查。现在没有能直接接上的实时源{known}；"
                        "当地要是有公开的 GTFS-RT，可以接到你的部署上（做法见 {doc}，有的要你本人申请 key）。要不要我先找找这一带有没有？"
                        "不配就照现在用免费的 Transitous，按时刻表。",
               trip_places="这趟去的地方", known="（{names} 是自有接口，还没有适配器）",
               must_go_default="用户没提必须去的地方，按没有算", realtime_default="这趟不配实时数据，用 Transitous（按时刻表）",
               save_mode="改计划时碰到没核过的事实（例：营业时间），你要哪种？① 主动：我直接存，回答里说清哪条没核，回“撤回”就恢复上一版；"
                         "② 谨慎：先问你，你回话后再存。不回就按{default}；以后随时一句话能改。",
               save_mode_default="用户没选存前问不问，按{default}", modes=dict(proactive="主动", cautious="谨慎"),
               offer="我可以帮你起草询问内容（{languages}）。", join="、", source_on="开", source_off="不配",
               layer=dict(user="用户说的", inference="我的推断", default="我的默认", agent="我定的", plan="计划里的", table="我的默认"),
               mine="标“我的推断”“我的默认”“我定的”的是你自己的，不说成用户要的。", yields="带 conflicts_with_user 的和用户说的冲突，照用户说的。"),
    "en": dict(more="{n} more not listed; state(view='memory') lists them; explain(record_id) gives one with its words and source.", must="must", inferred="inferred",
               pending="long-term entry awaiting confirmation, applied until answered",
               next="Before answering, go through the {n} entries in consider: say which you use and which you trade off (and why); "
                    "a must cannot change without asking the user; a stable entry changes only on the user's own words this turn.",
               ask_next="Ask the questions in ask.",
               ask_urgent="End the first message with the say of each ask, options and default included, and ask nothing else; until answered plan with the default.", people="{id}: {name}", destination="{areas} ({start} to {end})",
               priority={"must": "must-see (marked in the plan)", "recommended": "recommended"},
               must_go="Is there any place you must go to, or a time you must keep? If you don't say, I take it there is none.",
               realtime="{regions}: no real-time transport source is connected, so departures are timetable only and delays and "
                        "cancellations have to be checked in the local app. No real-time source can be connected directly yet{known}; "
                        "if there is an open GTFS-RT feed here, it can be added to your deployment (how: {doc}; some need a key you apply "
                        "for yourself). Shall I look for one? Without it I keep using the free Transitous timetable.",
               trip_places="The places on this trip", known=" ({names}: their own APIs, no adapter yet)",
               must_go_default="The user named no must-go place; taken as none", realtime_default="No real-time data on this trip; Transitous timetable",
               save_mode="When a change brings in facts nobody has checked (e.g. opening hours), which do you want? 1 Proactive: I save it "
                         "and say which facts are unchecked; reply “undo” to get the previous version back. 2 Cautious: I ask first and "
                         "save after your answer. Without an answer I keep {default}; you can switch any time in one sentence.",
               save_mode_default="The user chose no save mode; {default} kept", modes=dict(proactive="proactive", cautious="cautious"),
               offer="I can draft what to ask, in {languages}.", join=", ", source_on="on", source_off="not set up",
               layer=dict(user="user said", inference="my inference", default="my default", agent="my decision", plan="in the plan",
                          table="my default"),
               mine="Lines marked “my …” are your own: never say the user wants them.",
               yields="A line with conflicts_with_user conflicts with what the user said: follow the user's."),
}


@cache
def table() -> dict:
    data = yaml.safe_load((files(__package__) / "consider.yaml").read_text(encoding="utf-8"))
    kinds = data["kinds"]
    for name, rule in data["scenarios"].items():
        unknown = [kind for kind in rule["kinds"] if kind not in kinds]
        if unknown:
            raise ValueError(f"consider.yaml scenario {name} names unknown kinds {unknown}")
    for name, kind in kinds.items():
        if kind["stability"] not in ("stable", "changing"):
            raise ValueError(f"consider.yaml kind {name} must be stable or changing")
    return data


def words(language: str) -> dict:
    return WORDS["en" if language == "en" else "zh"]


def is_setting(item: dict) -> bool:
    return item.get("kind") == SETTING


def setting_kind(key: str) -> str | None:
    return table()["settings"].get(key.split(":", 1)[0])


def long_term(item: dict) -> bool:
    """Said as lasting (long_term) or imported from the profile into this trip (origin)."""
    return bool(item.get("long_term") or item.get("origin"))


def kind_of(item: dict) -> str:
    """The memory kind of a ledger item (consider.yaml kinds)."""
    if is_setting(item):
        return setting_kind(item["key"]) or "note"
    if long_term(item):
        return "long_term"
    return {"goal": "want_to_go", "preference": "preference"}.get(item["kind"], "rule")


def overrides(items: list[dict]) -> dict[str, str]:
    """The user's `stability:<kind>` settings: this trip's over long-term ones."""
    found: dict[str, str] = {}
    for item in sorted((item for item in items if is_setting(item) and item["key"].startswith("stability:")
                        and item.get("status") in ("active", "pending") and item.get("value") in ("stable", "changing")),
                       key=lambda item: not long_term(item)):
        found[item["key"].split(":", 1)[1]] = item["value"]
    return found


def stability(kind: str, overridden: dict[str, str] | None = None) -> str:
    return (overridden or {}).get(kind) or table()["kinds"][kind]["stability"]


def stable_plan_paths(overridden: dict[str, str] | None = None) -> dict[str, str]:
    """Plan paths that only the user's own words this turn change: {path: kind} for the stable kinds that name some."""
    return {path: kind for kind, rule in table()["kinds"].items() for path in rule.get("plan_paths", [])
            if stability(kind, overridden) == "stable"}


# --- this trip's sources and notes ----------------------------------------------------------------------------------

def areas_of(plan: dict | None) -> list[str]:
    """The trip's and its days' areas, lower case: what the region table and the transit sources match words in."""
    return [str(area).casefold() for area in [*((plan or {}).get("areas") or []), *(day.get("area") for day in (plan or {}).get("days", []))]
            if area]


def regions_of(plan: dict | None, areas: list[str] | None = None) -> list[dict]:
    """The region-table rows this trip (or these `areas`) touches: rows whose words occur in an area; else the default."""
    from tripwright.render.regions import table as regions

    said = " ".join(areas_of(plan) if areas is None else areas)
    rows = [row for row in regions()["regions"] if any(word.casefold() in said for word in row.get("match") or [])]
    return rows or [next(row for row in regions()["regions"] if row["id"] == "default")]


def layer(entry: dict) -> str:
    """Whose a consider entry is (S5): `user` (said, set or decided by the user), the agent's `inference`, `default` or
    `agent` (a decision it made), `plan` (the committed plan's people, destination and places) or `table` (the product's
    region table). Words for each are WORDS layer."""
    source = entry.get("from") or {}
    if "decided_by" in entry:
        return "user" if entry["decided_by"] == "user" else "agent"
    if "plan" in source or "table" in source:
        return "plan" if "plan" in source else "table"
    return basis_layer(source.get("basis"))


def basis_layer(basis: str | None) -> str:
    """`user`, or the agent's `default` or `inference` (the basis an entry has when none was sent)."""
    if basis in USER_LAYER:
        return "user"
    return "default" if basis == "recommended_default" else "inference"


def origin(item: dict) -> dict:
    return {"record": item["id"], "event": (item.get("source") or {}).get("event"), "basis": (item.get("source") or {}).get("basis"),
            "tier": "long_term" if long_term(item) else "trip"}


def settings(store, owner: str, *, at: str) -> list[dict]:
    """Active setting entries of the trip, this trip's first, then long-term ones; imported entries the user said are
    not used on this trip are left out (Ledger.current)."""
    from tripwright.ledger import Ledger

    found = [item for item in Ledger(store).current(owner, at=at)["items"] if is_setting(item) and item["status"] in ("active", "pending")]
    return sorted(found, key=lambda item: long_term(item))


def best(entries: list[dict], key: str, place: str | None = None) -> dict | None:
    """The entry in effect for a key (and a region, for scoped ones): this trip's before long-term, the newest first."""
    matching = [item for item in entries if item["key"] == key and (place is None or (item.get("scope") or {}).get("place", "*") in ("*", place))]
    if place is not None:
        matching.sort(key=lambda item: (item.get("scope") or {}).get("place", "*") == "*")
    return matching[0] if matching else None


def language_names(codes: list[str], language: str) -> list[str]:
    names = table()["languages"]
    key = "en" if language == "en" else "zh"
    return [names.get(code, {}).get(key, code) for code in codes]


def sources(store, owner: str, plan: dict | None, *, at: str, language: str = "zh", region: str | None = None) -> dict:
    """This trip's sources and notes in effect, each with where it comes from: `{regions, entries, languages, apps,
    reports, realtime}`. `region` narrows to one row of the region table (a lookup's), else the trip's regions.
    `reports` are the app choices in the form render.regions.choose reads; `realtime` says whether this trip has
    answered the real-time question and what the region table offers."""
    from tripwright.render.regions import Tool, row as region_row, table as regions

    w = words(language)
    key = "en" if language == "en" else "zh"
    entries = settings(store, owner, at=at)
    overridden = overrides(entries)
    rows = [region_row(region)] if region else regions_of(plan)
    rows = [dict(row, name=row.get("name_en", row["name"]) if key == "en" else row["name"]) for row in rows]
    found = []

    def add(entry_id: str, kind: str, text: str, source: dict, **extra):
        found.append(dict(id=entry_id, kind=kind, text=text, stability=stability(kind, overridden), **{"from": source}, **extra))

    for name, product in regions()["sources"].items():
        add(f"source:{name}", "source", f"{product[key]}：{w['source_on']}" if key == "zh" else f"{product[key]}: {w['source_on']}",
            {"table": "regions.yaml", "row": f"sources.{name}"})
    for item in entries:
        if item["key"].startswith("source:") and best(entries, item["key"]) is item:
            add(item["id"], "source", item["text"], origin(item), **status_of(item, store, owner))
    apps, reports = {}, []
    for row in rows:
        chosen = best(entries, "app:timetable", row["id"])
        tool_name = timetable_tool_of(chosen) if chosen else None
        if tool_name is not None:
            apps[row["id"]] = tool_name
            reports.append(dict(kind="user_said", region=row["id"], timetable=tool_name, why=chosen["text"], source_event=chosen["id"]))
            add(chosen["id"], "app", chosen["text"], origin(chosen), region=row["id"], **status_of(chosen, store, owner))
        else:
            apps[row["id"]] = row["timetable"]
            tool = Tool(row["timetable"])
            add(f"app:{row['id']}", "app", f"{row['name']}：{tool.app(language)}（{row['why'][key]}）" if key == "zh"
                else f"{row['name']}: {tool.app(language)} ({row['why'][key]})",
                {"table": "regions.yaml", "row": row["id"]}, region=row["id"], status=row["status"])
    chosen = best(entries, "ask_languages")
    chosen_codes = ask_languages_of(chosen) if chosen else None
    if chosen_codes:
        codes = list(dict.fromkeys(["en", *chosen_codes]))
        source = origin(chosen)
    else:
        codes = list(dict.fromkeys(["en", *(code for row in rows for code in row.get("languages") or [])]))
        source = {"table": "regions.yaml", "row": "+".join(row["id"] for row in rows)}
    add(source.get("record") or "ask_languages", "ask_languages", w["join"].join(language_names(codes, language)), source, value=codes)
    seen = set()
    for item in entries:
        if item["key"].startswith("note:") and best(entries, item["key"]) is item:
            seen.add(item["text"])
            add(item["id"], "note", item["text"], origin(item), **status_of(item, store, owner))
    for row in rows:
        for index, note in enumerate(row.get("notes") or []):
            if note[key] not in seen:
                seen.add(note[key])
                add(f"note:{row['id']}:{index}", "note", note[key], {"table": "regions.yaml", "row": row["id"]}, status=note.get("status", "inferred"))
    for item in entries:
        if item["key"] == "must_go" or item["key"].startswith("stability:"):
            add(item["id"], setting_kind(item["key"]), item["text"], origin(item), **status_of(item, store, owner))
    options = list({option["id"]: option for row in rows for option in row.get("realtime") or []}.values())
    configured = any(item["key"].startswith("source:") for item in entries)
    connected = transit_sources.for_areas(" ".join(areas_of(plan)))
    for source in connected:
        add(f"source:{source['id']}", "source", f"{source['name'][key]}：{w['source_on']}" if key == "zh" else
            f"{source['name'][key]}: {w['source_on']}", {"table": transit_sources.ENV, "row": source["id"]})
    # The areas no deployment source with real time covers, and the region rows they fall in (R-07: those are named).
    live = [word for source in connected if source["realtime"] for word in source["match"]]
    missing = [area for area in areas_of(plan) if not any(word in area for word in live)]
    uncovered = [row for row in (regions_of(plan, missing) if missing else []) if row["id"] != "default"]
    named = [row.get("name_en", row["name"]) if key == "en" else row["name"] for row in uncovered]
    # The region table's real-time sources there: their own APIs, no adapter yet, so the question names them as such.
    known = list(dict.fromkeys(option.get("name") or option[key] for row in uncovered for option in row.get("realtime") or []))
    return dict(regions=[dict(id=row["id"], name=row["name"]) for row in rows], entries=found, languages=codes, apps=apps,
                reports=reports, realtime=dict(configured=configured, options=[option[key] for option in options], known=known,
                                               live=not missing, missing=named, doc=transit_sources.DOC[key]))


def status_of(item: dict, store, owner: str) -> dict:
    """`pending` for an imported long-term entry the user has not confirmed for this trip; `inferred` for the agent's."""
    from tripwright.ledger import Ledger

    if (Ledger(store).carried(owner).get(item["id"]) or {}).get("status") == "pending":
        return dict(status="pending")
    if (item.get("source") or {}).get("basis") == "agent_inference":
        return dict(status="inferred")
    return {}


# --- the list for one question -------------------------------------------------------------------------------------


LINKS = ("same_object_as", "exclusive_with", "supersedes", "exception_of", "competes_with")


def one_hop(store, owner: str, item_ids: list[str], decision_ids: list[str]) -> tuple[list[str], list[str], dict]:
    """The records in force one link away from what this question selected (2026-11-12): what a selected decision
    depends on and what depends on it, and the items a selected item is declared the same as, exclusive with or
    replaces. Each added record says which link brought it, so the agent sees the user's chain before proposing."""
    items = {item["id"]: item for item in store.all("items", owner) if item["status"] in ("active", "pending")}
    decisions = {decision["id"]: decision for decision in store.all("decisions", owner) if decision["status"] in ("active", "review")}
    keys = {item["key"]: item_id for item_id, item in items.items()}
    linked: dict[str, dict] = {}

    def add(record_id: str, relation: str, of: str):
        record_id = keys.get(record_id, record_id)
        if record_id in item_ids or record_id in decision_ids or record_id in linked:
            return
        if record_id in items or record_id in decisions:
            linked[record_id] = dict(relation=relation, of=of)

    for decision_id in decision_ids:
        for upstream in (decisions.get(decision_id) or {}).get("depends_on", []):
            add(upstream, "depends_on", decision_id)
    selected = set(item_ids) | set(decision_ids)
    for decision_id, decision in decisions.items():
        for upstream in decision.get("depends_on", []):
            if keys.get(upstream, upstream) in selected:
                add(decision_id, "depended_on_by", keys.get(upstream, upstream))
    for item_id in item_ids:
        item = items.get(item_id) or {}
        for name in LINKS:
            for target in [*(item.get(name) or []), *((item.get("relations") or {}).get(name) or [])]:
                add(target, name, item_id)
    return ([*item_ids, *[record_id for record_id in linked if record_id in items]],
            [*decision_ids, *[record_id for record_id in linked if record_id in decisions]], linked)


def build(store, owner: str, *, pack: dict | None, plan: dict | None, scenario: str, at: str, language: str = "zh",
          limit: int | None | str = "scenario") -> dict:
    """`{entries, more, next}` for a turn: the pack's preferences, rules and decisions, the plan's people, destination
    and places, and this trip's sources and notes, in the order of consider.yaml, cut at the scenario's limit. Without
    a pack (state view memory), every current item and decision and everyone; `limit=None` lists all."""
    from tripwright.ledger import Ledger

    w = words(language)
    rule = table()["scenarios"]["scratch" if not plan or pack is None else scenario]
    kinds = set(rule["kinds"])
    overridden = overrides(store.all("items", owner))
    ledger = Ledger(store)
    carried = ledger.carried(owner)
    if pack is None:
        view = ledger.current(owner, at=at)
        item_ids = [item["id"] for item in view["items"] if item["status"] == "active" and not is_setting(item)]
        decision_ids = [decision["id"] for decision in view["decisions"]]
        people = ["*"]
    else:
        item_ids, decision_ids = pack["required"]["items"]["ids"], pack["required"]["decisions"]["ids"]
        people = pack["header"]["people"]
    item_ids, decision_ids, linked = one_hop(store, owner, list(item_ids), list(decision_ids))
    found = []
    for item_id in item_ids:
        item = store.get("items", owner, item_id)
        kind = kind_of(item)
        extra = dict(must=True) if item["strength"] in ("must", "forbid") else {}
        if (carried.get(item_id) or {}).get("status") == "pending":
            extra["status"] = "pending"
        elif item["source"].get("basis") == "agent_inference":
            extra["status"] = "inferred"
        if item.get("relations", {}).get(CONFLICTS_USER):
            extra[CONFLICTS_USER] = item["relations"][CONFLICTS_USER]
        if item_id in linked:
            extra["linked"] = linked[item_id]
        found.append(dict(id=item_id, kind=kind, text=item["text"], stability=stability(kind, overridden), **{"from": origin(item)}, **extra))
    for decision_id in decision_ids:
        decision = store.get("decisions", owner, decision_id)
        found.append(dict(id=decision_id, kind="decision", text=f"{decision['question']} → {decision['choice']}",
                          stability=stability("decision", overridden), must=bool(decision.get("must")),
                          decided_by=decision["decided_by"], **{"from": origin(decision)},
                          **(dict(linked=linked[decision_id]) if decision_id in linked else {})))
    if plan:
        found.append(dict(id=f"trip:{plan['id']}/areas", kind="destination", stability=stability("destination", overridden),
                          text=w["destination"].format(areas=w["join"].join(plan.get("areas") or []), start=plan["start"], end=plan["end"]),
                          **{"from": {"plan": "/areas"}}))
        for index, person in enumerate(plan.get("people", [])):
            if "*" in people or person["id"] in people:
                found.append(dict(id=f"person:{person['id']}", kind="person", text=w["people"].format(id=person["id"], name=person.get("name", person["id"])),
                                  stability=stability("person", overridden), **{"from": {"plan": f"/people/{index}"}}))
        for place in plan.get("places", []):
            if place.get("priority") in ("must", "recommended"):
                found.append(dict(id=f"place:{place['id']}", kind="want_to_go", text=f"{place['name']}（{w['priority'][place['priority']]}）"
                                  if language != "en" else f"{place['name']} ({w['priority'][place['priority']]})",
                                  stability=stability("want_to_go", overridden), **{"from": {"plan": f"/places/{place['id']}"}}))
    found += sources(store, owner, plan, at=at, language=language)["entries"]
    order = table()["order"]
    # S5 (METHOD 3.2): each line says whose it is; musts and the user's own lines are never cut, whatever their kind;
    # the limit cuts the rest (the agent's, the plan's, the region table's), in the kind order.
    whose = [(dict(entry, layer=w["layer"][layer(entry)]), layer(entry)) for entry in found if entry["kind"] in kinds]
    listed = sorted(whose, key=lambda pair: (not pair[0].get("must"), pair[1] != "user", order.index(pair[0]["kind"])))
    kept = [entry for entry, code in listed if entry.get("must") or code == "user"]
    others = [entry for entry, code in listed if not (entry.get("must") or code == "user")]
    limit = rule["limit"] if limit == "scenario" else limit
    room = None if limit is None else max(limit - len(kept), 0)
    shown, rest = kept + others[:room], others[room:] if room is not None else []
    hints = ([w["mine"]] if any(code in ("inference", "default", "agent") for entry, code in listed if entry in shown) else []) + (
        [w["yields"]] if any(entry.get(CONFLICTS_USER) for entry in shown) else [])
    result = dict(entries=shown, more=len(rest), next=(" " if language == "en" else "").join([w["next"].format(n=len(shown)), *hints]),
                  hints=hints)  # the hints alone, for the first message (trip60); turn returns only entries, more, more_how
    if rest:
        result["more_how"] = w["more"].format(n=len(rest))
    return result


# --- what to ask, and what silence means ----------------------------------------------------------------------------

def _window(scope: dict | None) -> dict:
    return {key: (scope or {}).get(key) for key in ("start", "end") if (scope or {}).get(key)}


def settled(store, owner: str) -> list[dict]:
    """What earlier turns took as answered by silence (`defaults`), kept with their contexts: runtime state, not the
    ledger, so a question the host may never have shown writes no record; a rebuilt store asks once more."""
    return [entry for context in store.all("contexts", owner) for entry in context.get("settled") or []]


def must_go_answered(store, owner: str, scope: dict | None, *, at: str) -> bool:
    """Whether this range (the trip, or the days asked about) has an answer about must-go places: a `must_go` setting
    whose scope contains it, a must the user decided or stated inside it, or silence after the question (`settled`)."""
    from tripwright.ledger import Ledger, Scope, contains, overlaps

    asked = Scope.model_validate(_window(scope))
    if any(entry["id"] == "must_go" and contains(Scope.model_validate(entry.get("scope") or {}), asked) for entry in settled(store, owner)):
        return True
    view = Ledger(store).current(owner, at=at)
    for item in view["items"]:
        if item["status"] not in ("active", "pending"):
            continue
        if is_setting(item) and item["key"] == "must_go" and contains(Scope.model_validate(_window(item.get("scope"))), asked):
            return True
        if item["kind"] == "goal" and item["strength"] == "must" and overlaps(Scope.model_validate(item.get("scope") or {}), asked):
            return True
    return any(decision.get("must") and overlaps(Scope.model_validate(decision.get("scope") or {}), asked) for decision in view["decisions"])


def asks(store, owner: str, plan: dict | None, *, scenario: str, scope: dict | None, at: str, language: str = "zh",
         known: dict | None = None) -> list[dict]:
    """The questions this answer must ask: must-go places when it plans a range not asked about yet (R-58); real-time
    data when the destination is set, this trip has no source setting and no transit source of the deployment with
    real time covers its areas (R-67; the question names the regions and links the setup guide, R-07); once, when a plan is changed, whether
    to save changes with unverified facts before the user answers (save mode, 2026-11-13). Each says how to record
    the answer."""
    w = words(language)
    found = []
    planning = scenario in SCENARIOS or not plan
    if planning and not must_go_answered(store, owner, scope, at=at):
        found.append(dict(id="must_go", say=w["must_go"], scope=_window(scope), default=w["must_go_default"],
                          record=dict(items=[dict(kind=SETTING, key="must_go", value="none or named", subject=["*"], scope=_window(scope),
                                                  strength="prefer", quote="<the user's words>", text="<one sentence>",
                                                  source={"event": "this", "basis": "user_explicit"})]),
                          then="Places the user names as musts become user decisions with must: true (propose)."))
    known = known or sources(store, owner, plan, at=at, language=language)
    realtime = known["realtime"]
    if plan and planning and not realtime["configured"] and not realtime.get("live") \
            and not any(entry["id"] == "realtime" for entry in settled(store, owner)):
        known_names = w["known"].format(names=w["join"].join(realtime["known"])) if realtime["known"] else ""
        found.append(dict(id="realtime", say=w["realtime"].format(regions=w["join"].join(realtime["missing"]) or w["trip_places"],
                                                                  known=known_names, doc=realtime["doc"]),
                          doc=realtime["doc"], default=w["realtime_default"], then=REALTIME_THEN,
                          record=dict(items=[dict(kind=SETTING, key="source:realtime", value={"on": "true or false", "which": "<id>"},
                                                  subject=["*"], strength="prefer", quote="<the user's words>", text="<one sentence>",
                                                  source={"event": "this", "basis": "user_explicit"})])))
    if plan and planning and not save_mode_answered(store, owner, at=at):
        default = w["modes"][deployment_mode()]
        found.append(dict(id="save_mode", say=w["save_mode"].format(default=default), default=w["save_mode_default"].format(default=default),
                          record=dict(items=[dict(kind=SETTING, key="save_mode", value="proactive or cautious", subject=["*"],
                                                  strength="prefer", long_term=True, quote="<the user's words>", text="<one sentence>",
                                                  source={"event": "this", "basis": "user_explicit"})])))
    return found


# --- save mode (2026-11-13: two modes the user chooses; ask less, and ask with options) -----------------------------

MODES = ("proactive", "cautious")
MODE_WORDS = {"proactive": "proactive", "主动": "proactive", "agent": "proactive", "cautious": "cautious", "谨慎": "cautious",
              "ask": "cautious"}


def deployment_setting() -> str | None:
    """The operator's TRIPWRIGHT_SAVE_UNVERIFIED as a mode, or None when it is not set (or not one of its two values)."""
    import os

    return {"agent": "proactive", "ask": "cautious"}.get((os.environ.get("TRIPWRIGHT_SAVE_UNVERIFIED") or "").strip().lower())


def deployment_mode() -> str:
    """The mode of a user who has not chosen: TRIPWRIGHT_SAVE_UNVERIFIED=ask is cautious, `agent` or no value proactive
    (the user, 2026-11-14: "未选模式时默认主动模式")."""
    return deployment_setting() or "proactive"


def save_mode(store, owner: str, *, at: str) -> dict:
    """Whether a change that brings in unverified outside facts is saved in the turn that proposed it (proactive) or
    after the user's answer (cautious): the user's `save_mode` setting, this trip's before a long-term one, else the
    deployment's (proactive unless the operator set `ask`). `{mode, by, record?}`, by `user`, `deployment` (the
    operator's variable) or `default` (neither)."""
    chosen = best([item for item in settings(store, owner, at=at) if item["key"] == "save_mode" and said_by_user(store, owner, item)],
                  "save_mode")
    mode = mode_of(chosen) if chosen else None
    if mode:
        return dict(mode=mode, by="user", record=chosen["id"])
    return dict(mode=deployment_mode(), by="deployment" if deployment_setting() else "default")


def said_by_user(store, owner: str, item: dict) -> bool:
    """Whether the user's own message set this entry: its basis is not the agent's (agent_inference), and the message
    it names was received as the user's words (user_verbatim or host_restatement) from a person of the trip. Only such a
    `save_mode` counts: the mode is the user's choice (2026-11-13), and fix3-judge's 4th probe showed an agent's own
    `save_mode=proactive`, quoting the user's request to move a dinner, turning the proactive mode on."""
    from tripwright.ledger import USER_NATURES, Ledger

    source = item.get("source") or {}
    if source.get("basis") == "agent_inference":
        return False
    ledger = Ledger(store)
    try:
        received = ledger._message(owner, source.get("event") or "").get("received") or {}
    except ValueError:
        return False
    people = {person["id"] for person in ledger._plan(owner).get("people", [])}
    return received.get("nature") in USER_NATURES and received.get("speaker") in people


def mode_of(item: dict) -> str | None:
    """The mode a save_mode setting names: its value, else one mode word in its text. GPT-6 Luna recorded the setting
    three times in three runs with the mode only in the text ("proactive", "主动模式：…") and no value (2026-11-13)."""
    mode = MODE_WORDS.get(str(item.get("value") or "").strip().lower())
    if mode:
        return mode
    said = {MODE_WORDS[word] for word in ("proactive", "主动", "cautious", "谨慎") if word in str(item.get("text") or "").lower()}
    return said.pop() if len(said) == 1 else None


# The setting keys the service reads (ledger.Item.kind's description), exact or by prefix. An unrecognized custom key
# is normalized into `note:<slug>` at ingest so it takes effect immediately (attaching a non-blocking hint when close
# to a built-in key); exact mis-prefixed fixed keys (`setting:save_mode`) and bare prefixes stay in `setting_not_in_effect`
# (2026-11-13: GPT-6 Luna wrote key=setting:save_mode; the mode stayed cautious and the model did not know).
SETTING_KEYS = ("must_go", "save_mode", "ask_languages", "app:timetable", "share_page")
SETTING_PREFIXES = ("source:", "note:", "stability:")
SETTING_BARE_PREFIXES = ("source", "note", "stability", "app")
SETTING_AS_NOTE = dict(
    zh="key「{original}」不是固定设置键，已自动收成 {key} 并立即生效（之后会出现在行程的 consider 里）。"
       "如属个人偏好、水平或习惯，以后也可用 kind=preference（key 自定，如 key={slug}）或 record.facts。",
    en="key {original!r} is not a built-in setting key; saved as {key!r} and in effect now (it will appear in consider). "
       "For personal preferences, skill levels or habits, you may also use kind=preference (with your own key, e.g. "
       "key={slug!r}) or record.facts.",
)
SETTING_HINT_VALUES = {
    "save_mode": ("proactive 或 cautious", "proactive or cautious"),
    "ask_languages": ("语言代码列表", "a list of language codes"),
    "app:timetable": ("regions.yaml 里的时刻表工具", "a timetable tool from regions.yaml"),
    "must_go": ("none 或 named", "none or named"),
    "share_page": ("on、no 或 off", "on, no or off"),
}
NOT_IN_EFFECT = dict(
    zh=dict(key="key「{key}」不是服务会读的设置", key_like="key「{key}」不是服务会读的设置，像是「{like}」",
            value="value 缺或不对：{need}", agent="来源是 agent 的推断（basis=agent_inference），这条设置只认用户自己的话",
            speaker="它引的那条消息没有行程里的说话人（turn 的 speaker 要填行程里的人的编号），这条设置只认用户本人说的",
            other="另有一条同 key 的设置在生效（{other}）",
            how="用户确实这样说了，就在下一次 turn 的 record 里重记：kind=setting，key={key}，{value}subject=[\"*\"]，source.event=\"this\"，turn 带 speaker；"
                "用户没这样说就不用重记，回答里也别说已经改了。",
            how_custom="偏好、水平、习惯这类信息请改用 kind=preference（key 自定，如 key=snowboard_level，会进入每次行程的 consider 与 pack）或 record.facts；"
                       "普通行程备注用 kind=setting、key=note:<主题>（如 note:snowboard_level）；"
                       "固定系统设置键只认 save_mode、must_go、ask_languages、app:timetable、share_page、source:<id>、stability:<kind>。"),
    en=dict(key="key {key!r} is no setting the service reads", key_like="key {key!r} is no setting the service reads; it looks like {like!r}",
            value="the value is missing or wrong: {need}", agent="its basis is the agent's inference (agent_inference); this setting counts only from the user's own words",
            speaker="the message it cites has no speaker who is a person of the trip (pass speaker, a person ID, to turn); this setting counts only from the user",
            other="another setting with this key is in force ({other})",
            how="If the user did say so, record it again in the next turn's record: kind=setting, key={key}, {value}subject=[\"*\"], "
                "source.event=\"this\", with the turn's speaker; if not, do not record it again, and do not say it was changed.",
            how_custom="For preferences, skill levels or habits, use kind=preference (with your own key, e.g. key=snowboard_level — "
                       "it enters consider and pack) or record.facts; for a trip note use kind=setting with key=note:<slug> "
                       "(e.g. note:snowboard_level); built-in setting keys are save_mode, must_go, ask_languages, app:timetable, "
                       "share_page, source:<id>, stability:<kind>."))
VALUE_NEEDS = {"save_mode": ("proactive or cautious", "value=proactive 或 cautious，"),
               "stability:": ("stable or changing", "value=stable 或 changing，"),
               "ask_languages": ("a list of language codes", "value=语言代码列表，"),
               "app:timetable": ("a timetable tool from regions.yaml", "value=regions.yaml 里的时刻表工具，"),
               "share_page": ("on, no or off", "value=on、no 或 off，")}
# Settings that count only from the user's own words with a speaker of the trip (said_by_user): the mode of saving is
# the user's choice, and a public page puts the trip online. share_page used the rule (site/publish.answer) without
# this check, so a yes recorded without the turn's speaker was dropped in silence (a real host, 2026-12-16).
SAID_BY_USER = ("save_mode", "share_page")


def share_choice_of(item: dict) -> dict | None:
    """What a `share_page` setting answers, as site/publish.answer reads it: a CHOICES word or a boolean; else None."""
    from tripwright.site.publish import CHOICES

    value = item.get("value")
    if isinstance(value, bool):
        return dict(publish=value)
    return CHOICES.get(str(value).strip().casefold())


def ask_languages_of(item: dict) -> list[str] | None:
    """The language codes an `ask_languages` setting names: a non-empty list of non-empty strings."""
    value = item.get("value")
    if isinstance(value, list) and value and all(isinstance(code, str) and code.strip() for code in value):
        return [code.strip() for code in value]
    return None


def timetable_tool_of(item: dict) -> str | None:
    """The timetable tool an `app:timetable` setting names when it exists in regions.yaml."""
    from tripwright.render.regions import table as regions

    value = item.get("value")
    return value if isinstance(value, str) and value in regions()["tools"] else None


def _exact_setting_tail(key: str) -> str | None:
    tail = key.rsplit(":", 1)[-1].rsplit(".", 1)[-1]
    if tail in SETTING_KEYS:
        return tail
    if key.startswith("setting:"):
        after = key[len("setting:"):].strip()
        if after in SETTING_KEYS:
            return after
    return None


def _setting_like(key: str) -> str | None:
    """Built-in setting key that `key` has as an exact mis-prefixed tail or is close to (main's key-only matcher)."""
    from difflib import get_close_matches

    exact = _exact_setting_tail(key)
    if exact is not None:
        return exact
    return next(iter(get_close_matches(key, SETTING_KEYS, n=1, cutoff=0.6)), None)


def auto_note_key(key: str) -> str | None:
    """Normalize any unrecognized custom `kind=setting` key (such as `snowboard_level`, `travel_mode`, or `save_mod`)
    into canonical `note:<slug>` so it takes effect immediately in `consider`. Returns None for built-in keys,
    valid prefixes, empty/bare built-in prefixes (`note`, `source`, `stability`, `app`), and exact mis-prefixed
    built-in keys (`setting:save_mode`), which keep existing `setting_not_in_effect` behavior."""
    raw = str(key or "").strip()
    if not raw:
        return None
    if raw in SETTING_KEYS or any(raw.startswith(prefix) and len(raw) > len(prefix) for prefix in SETTING_PREFIXES):
        return None
    if raw.rstrip(":") in SETTING_BARE_PREFIXES:
        return None
    if _exact_setting_tail(raw) is not None:
        return None
    slug = raw[len("setting:"):].strip() if raw.startswith("setting:") else raw
    if not slug or slug.rstrip(":") in SETTING_BARE_PREFIXES:
        return None
    return f"note:{slug}"


def setting_as_note_receipt(item_id: str, original_key: str, new_key: str, *, language: str = "zh") -> dict:
    slug = new_key.removeprefix("note:")
    en = language == "en"
    note = SETTING_AS_NOTE["en" if en else "zh"].format(original=original_key, key=new_key, slug=slug)
    like = _setting_like(original_key)
    if like:
        val = SETTING_HINT_VALUES.get(like)
        if en:
            need = f" (value {val[1]})" if val else ""
            note += f" If you meant {like!r}, record it again with key={like}{need}."
        else:
            need = f"（值 {val[0]}）" if val else ""
            note += f"若你要的是 {like}，请改记 key={like}{need}。"
    return dict(id=item_id, original_key=original_key, key=new_key, note=note,
                **(dict(like=like) if like else {}))


def setting_not_in_effect(store, owner: str, item: dict, *, at: str, language: str = "zh") -> dict | None:
    """Why a recorded setting does not take effect, and how to record it again; None when it does. One check for every
    setting: a key the service reads, a value it can use, for `save_mode` and `share_page` (SAID_BY_USER) the user's own
    words with a speaker of the trip, and no other entry of the same key in force. Returned in turn's `recorded` and in
    commit's receipt (2026-11-13: two of six proactive runs never switched and the model did not know)."""
    w = NOT_IN_EFFECT["en" if language == "en" else "zh"]
    en = language == "en"
    key = str(item.get("key") or "")
    known = key in SETTING_KEYS or any(key.startswith(prefix) and len(key) > len(prefix) for prefix in SETTING_PREFIXES)
    why, fixed, custom_help = None, key, False
    if not known:
        like = _setting_like(key)
        why = w["key_like"].format(key=key, like=like) if like else w["key"].format(key=key)
        if like:
            fixed = like
        else:
            custom_help = True
    else:
        rule = VALUE_NEEDS.get(key) or (VALUE_NEEDS["stability:"] if key.startswith("stability:") else None)
        value = item.get("value")
        bad = (key == "save_mode" and mode_of(item) is None
               or key.startswith("stability:") and value not in ("stable", "changing")
               or key == "ask_languages" and ask_languages_of(item) is None
               or key == "app:timetable" and timetable_tool_of(item) is None
               or key == "share_page" and share_choice_of(item) is None)
        if bad:
            why = w["value"].format(need=rule[0])
        elif key in SAID_BY_USER and (item.get("source") or {}).get("basis") == "agent_inference":
            why = w["agent"]
        elif key in SAID_BY_USER and not said_by_user(store, owner, item):
            why = w["speaker"]
        elif key not in ("app:timetable",):  # app:timetable is chosen per region
            entries = settings(store, owner, at=at)
            chosen = (save_mode(store, owner, at=at).get("record") if key == "save_mode"
                      else (best(entries, key) or {}).get("id"))
            if chosen is not None and chosen != item["id"]:
                why = w["other"].format(other=chosen)
    if why is None:
        return None
    if custom_help:
        return dict(id=item["id"], key=key, why=why, how=w["how_custom"])
    rule = VALUE_NEEDS.get(fixed) or (VALUE_NEEDS["stability:"] if fixed.startswith("stability:") else None)
    value = (f"value {rule[0]}, " if en else rule[1]) if rule else ""
    return dict(id=item["id"], key=key, why=why, how=w["how"].format(key=fixed, value=value))


def save_mode_answered(store, owner: str, *, at: str) -> bool:
    """Asked once: a `save_mode` setting, or silence after the question (`settled`)."""
    return save_mode(store, owner, at=at)["by"] == "user" or any(entry["id"] == "save_mode" for entry in settled(store, owner))


def defaults(store, owner: str, asked: list[dict], record: dict | None, *, at: str, language: str = "zh") -> list[dict]:
    """What the next message settles by silence when the user did not answer what the last turn asked: no must-go
    places (没提就当没有), no real-time source (不配). Called after this message's own records; each entry
    `{id, scope, text}` goes into this turn's context (`settled`) and the turn's `recorded.defaulted`."""
    w = words(language)
    said = {item.get("key") for item in (record or {}).get("items", []) if isinstance(item, dict)}
    found = []
    for question in asked:
        if question["id"] == "must_go" and "must_go" not in said and not must_go_answered(store, owner, question.get("scope"), at=at):
            found.append(dict(id="must_go", scope=question.get("scope") or {}, text=w["must_go_default"]))
        if question["id"] == "realtime" and not any(str(key).startswith("source:") for key in said) \
                and not any(item["key"].startswith("source:") for item in settings(store, owner, at=at)):
            found.append(dict(id="realtime", scope={}, text=w["realtime_default"]))
        if question["id"] == "save_mode" and "save_mode" not in said and not save_mode_answered(store, owner, at=at):
            found.append(dict(id="save_mode", scope={}, text=w["save_mode_default"].format(default=w["modes"][deployment_mode()])))
    return found


CALM_STYLE_RULE = {
    "zh": "照 say 摆事实、出处与默认，末句留“不改不用回”；禁加“请尽快/赶紧/抓紧/别忘了/千万别忘/务必尽快”等催促词或连环问号。",
    "en": 'State facts, source and default as in say; keep "no reply needed" and never add urging words ("ASAP", "hurry", "don\'t forget") or multiple questions.',
}


def format_calm_reminder(check: dict, *, language: str = "zh") -> str:
    """Server-assembled calm factual reminder for `cost_of_delay=True` checks with `facts` (R-29 / R-34).

    Contains zero urging words and omits missing optional fields cleanly without empty brackets or double punctuation.
    """
    facts = check.get("facts") or {}
    en = language == "en"
    what = str(facts.get("what") or check.get("question") or "").strip().rstrip("？?。.")
    price = str(facts.get("price") or "").strip()
    source = str(facts.get("source") or "").strip()
    fetched = str(facts.get("fetched_at") or facts.get("read_at") or facts.get("checked_at") or "").strip()
    avail = str(facts.get("availability") or "").strip()
    free_cancel = str(facts.get("free_cancel_until") or "").strip()
    deadline_raw = free_cancel or str(facts.get("deadline") or check.get("deadline") or check.get("due_at") or "").strip()
    deadline_disp = deadline_raw[:16].replace("T", " ") if deadline_raw else ""
    default_choice = str(check.get("default_choice") or "").strip()

    if en:
        src_parts = [part for part in (source, f"checked {fetched}" if fetched else "") if part]
        source_clause = f" ({', '.join(src_parts)})" if src_parts else ""
        avail_clause = f", {avail}" if avail else ""
        dl_label = "free cancel until" if free_cancel else "deadline"
        deadline_clause = f", {dl_label} {deadline_disp}" if deadline_disp else ""
        price_clause = f" is currently {price}" if price else ""
        default_clause = (
            f'Keeping "{default_choice}" as default; just say if you want to switch.'
            if default_choice else
            "Keeping the current plan as default; just say if you want to switch."
        )
        return f"FYI (no reply needed): {what}{price_clause}{source_clause}{avail_clause}{deadline_clause}. {default_clause}"

    src_parts = [part for part in (source, f"{fetched} 查" if fetched else "") if part]
    src_clause = f"（{'，'.join(src_parts)}）" if src_parts else ""
    avail_clause = f"，{avail}" if avail else ""
    dl_label = "免费退改截止" if free_cancel else "截止"
    deadline_clause = f"，{dl_label} {deadline_disp}" if deadline_disp else ""
    price_clause = f"现价 {price}" if price else ""
    default_clause = (
        f"目前先按“{default_choice}”排；不改不用回。"
        if default_choice else
        "目前先按现有安排留着；不改不用回。"
    )
    return f"顺带备忘：{what}{price_clause}{src_clause}{avail_clause}{deadline_clause}。{default_clause}"


def say_with_default(check: dict, language: str = "zh") -> str:
    """A pending question as the user reads it: the question, the other way when the check names one, and what happens
    without an answer. A question without its default leaves the user to guess what silence means."""
    question, default = str(check["question"]).strip(), str(check.get("default_choice") or "").strip()
    if not default or default in question:
        return question
    if language == "en":
        return f"{question}{'' if question[-1:] in '.?!' else '.'} Without an answer: {default}."
    return f"{question}{'' if question[-1:] in '。？！?' else '。'}不回就先{default}。"


def pending_asks(store, owner: str, at: str, *, subject: list[str] | None = None,
                 scope: dict | None = None, from_user: bool = True, language: str = "zh") -> list[dict]:
    """Single source of truth for urgency-tiered pending-check asks (W-2, revised 2026-12-17).

    - Non-user turns (`from_user=False`): ask nothing and mutate nothing.
    - Legacy / plain verification checks (`urgency is None`): never asked here.
    - `cost_of_delay=True` (tickets to buy, stays to book, free-cancel deadlines, sell-out risks): no deferral
      (`ask_after` defaults to `at`); asked once on the next user turn, then silent unless material facts change
      (resetting `asked_count=0` in `ledger.apply`) or the clock enters `< policy.DEADLINE_REASK_WINDOW` (48 h)
      before `facts['free_cancel_until']` or `due_at` (re-asked once via `deadline_reminded`).
    - `now`: asked in this turn; unanswered gets one last-call reminder inside `policy.NOW_LAST_CALL_WINDOW` (24 h)
      before `due_at`, then drops to `passive`.
    - `scheduled` (`cost_of_delay=False`): silent before `ask_after` (default `due_at - policy.SCHEDULED_DEFAULT_LEAD`);
      asked once on the first user turn in window, then demoted to `passive` if unanswered.
    - `passive` (`cost_of_delay=False`): never asked; shown only in the trip page's pending-decisions section.
    - Capped at `policy.ASKS_PER_TURN` (2), prioritizing `now` before `cost_of_delay` before `scheduled`.
    """
    from copy import deepcopy
    from tripwright import policy
    from tripwright.ledger import Scope, overlaps, people_overlap
    from tripwright.trip import aware

    if not from_user:
        return []
    subjects = subject or ["*"]
    req_scope = Scope.model_validate(scope or {})
    now_dt = aware(at)
    due: list[dict] = []
    for check in store.all("pending_checks", owner):
        if check.get("status") != "open":
            continue
        # R-30: checks owned by background agent or waiting on official release go to `verify_todo`, NEVER `turn.ask`.
        resolver = check.get("resolver")
        if resolver in ("agent", "unreleased"):
            continue
        urgency = check.get("urgency") or ("now" if resolver == "user" else None)
        if not urgency:
            continue
        if not (people_overlap(check["subject"], subjects)
                and overlaps(Scope.model_validate(check.get("scope") or {}), req_scope)):
            continue
        cost = bool(check.get("cost_of_delay"))
        if urgency == "passive" and not cost:
            continue
        deadline = check.get("deadline") or check.get("due_at")
        asked_n = int(check.get("asked_count") or 0)
        if cost:
            cancel_dl = (check.get("facts") or {}).get("free_cancel_until") or deadline
            if asked_n == 0:
                ask_after = check.get("ask_after")
                if ask_after is None or aware(ask_after) <= now_dt:
                    due.append(check)
            else:
                from tripwright.verify_ledger import parse_date_or_time
                cancel_dt = parse_date_or_time(cancel_dl, end_of_day=True) if cancel_dl else None
                in_reask_window = bool(
                    cancel_dt and not check.get("deadline_reminded")
                    and now_dt >= cancel_dt - policy.DEADLINE_REASK_WINDOW
                )
                if in_reask_window:
                    due.append(check)
            continue
        from tripwright.verify_ledger import parse_date_or_time
        dl_dt = parse_date_or_time(deadline, end_of_day=True) if deadline else None
        last_call = (urgency == "now" and asked_n == 1 and dl_dt is not None
                     and now_dt >= dl_dt - policy.NOW_LAST_CALL_WINDOW)
        if asked_n and not last_call:
            keep_reminder = urgency == "now" and asked_n == 1 and dl_dt is not None
            if urgency != "passive" and not keep_reminder:
                check["urgency"] = "passive"
                store.put("pending_checks", owner, check)
            continue
        ask_after = check.get("ask_after") or (
            (dl_dt - policy.SCHEDULED_DEFAULT_LEAD).isoformat()
            if urgency == "scheduled" and dl_dt is not None else None
        )
        if last_call or urgency == "now" or (ask_after and aware(ask_after) <= now_dt):
            due.append(check)
    from tripwright.verify_ledger import parse_date_or_time
    due.sort(key=lambda check: (
        (check.get("urgency") or ("now" if check.get("resolver") == "user" else "")) != "now",
        not bool(check.get("cost_of_delay")),
        parse_date_or_time(check.get("deadline") or check.get("due_at"), end_of_day=True) or now_dt,
    ))
    emitted = due[: policy.ASKS_PER_TURN]
    for check in emitted:
        check["asked_count"] = int(check.get("asked_count") or 0) + 1
        check["asked_at"] = at
        check["asked_facts"] = deepcopy(check.get("facts") or {})
        check["asked_due_at"] = check.get("due_at")
        if check.get("cost_of_delay"):
            cancel_dl = (check.get("facts") or {}).get("free_cancel_until") or check.get("deadline") or check.get("due_at")
            cancel_dt = parse_date_or_time(cancel_dl, end_of_day=True) if cancel_dl else None
            if cancel_dt and now_dt >= cancel_dt - policy.DEADLINE_REASK_WINDOW:
                check["deadline_reminded"] = True
        store.put("pending_checks", owner, check)
    out = []
    lang_key = "en" if language == "en" else "zh"
    for check in emitted:
        eff_urgency = check.get("urgency") or ("now" if check.get("resolver") == "user" else None)
        is_cod = bool(check.get("cost_of_delay"))
        has_facts = bool(check.get("facts"))
        say_text = format_calm_reminder(check, language=lang_key) if (is_cod and has_facts) else say_with_default(check, lang_key)
        entry = dict(
            id=check["id"], urgency=eff_urgency, say=say_text,
            default=check.get("default_choice"), consequence=check.get("consequence"),
            alternative=check.get("alternative"), by=check.get("deadline") or check.get("due_at"),
            record=dict(resolve_pending=[dict(id=check["id"], status="resolved",
                                              result="<what the user decided, or the default taken>")]),
        )
        if check.get("resolver"):
            entry["resolver"] = check["resolver"]
        if is_cod:
            entry["cost_of_delay"] = True
            entry["style_rule"] = CALM_STYLE_RULE[lang_key]
        if has_facts:
            entry["facts"] = check["facts"]
        out.append(entry)
    return out


def offer(languages: list[str], language: str = "zh") -> dict:
    """The one line an answer ends with when someone on site has to be asked (D-61 four), and what a draft must hold
    when the user wants one: English and the local languages, names and times as written, nothing invented."""
    w = words(language)
    names = language_names(languages, language)
    return dict(say=w["offer"].format(languages=w["join"].join(names)), languages=languages,
                spec=dict(languages=languages, required="English and every local language listed", sentences_per_language=4,
                          verbatim="place names, line numbers, times and names on bookings exactly as the tool results write them",
                          never="booking numbers, prices or times that no tool result or user message gave",
                          where="in the conversation only; a draft is not recorded"))
