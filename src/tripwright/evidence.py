from __future__ import annotations

from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from tripwright import storage
from tripwright.storage import identifier
from tripwright.trip import local_instant

# Web evidence (A5): what the host read on a page, recorded by the service with the service's own clock. How long each
# kind stays current, in hours: opening hours as in A2's refresh time; an event for a day; rules, places and standing
# prices (an entrance fee, a pass) for a month; a fare (a ticket or room price for given dates) for 12 hours, because
# fares change by the hour and an old one must not be quoted as today's (2026-12-12).
WEB_TYPES = ("rule", "opening_hours", "event", "place", "price", "fare", "other")
WEB_VALID_HOURS = dict(rule=720, opening_hours=168, event=24, place=720, price=720, fare=12, other=168)
# connector: the answer of another tool the app has connected (a fare search), with no page for the service to fetch
READ_FROM = ("page", "search_snippet", "connector")


def uncounted(evidence: dict) -> str | None:
    """Why a record does not count as a check, or None. A search snippet is what a search engine shows, not the page;
    a quote the service did not find on the fetched page is not on record as read there."""
    if evidence.get("read_from") == "search_snippet":
        return "it is a search snippet, not the page itself"
    if evidence.get("quote_found") is False:
        return "its quote was not found on the page"
    return None


def web_record(arguments: dict, *, quote_found: bool | str, check: str | None, at: datetime | None = None) -> dict:
    """The evidence record of one web check. `fetched_at` is the service's clock; a time the host sends is refused
    before this point."""
    recorded = (at or datetime.fromisoformat(storage.now())).astimezone(timezone.utc).replace(microsecond=0)
    kind, read_from = arguments["type"], arguments.get("read_from", "page")
    url = arguments.get("url")
    source = urlsplit(url).hostname if url else (arguments.get("source") or "unlinked")
    record = dict(id=identifier("EV"), kind="web", source=source, url=url,
                  quote=arguments["quote"], claim=arguments["claim"], type=kind, read_from=read_from,
                  quote_found=quote_found, value=dict(url=url, quote=arguments["quote"], claim=arguments["claim"]),
                  fetched_at=recorded.isoformat(), valid_until=(recorded + timedelta(hours=WEB_VALID_HOURS[kind])).isoformat(),
                  stale=False, synthetic=False, notes=[note for note in [check] if note],
                  date=arguments.get("date"), place_id=None, facts=[],
                  **({"place": arguments["place"]} if arguments.get("place") is not None else {}),
                  **({"from": arguments["from"]} if arguments.get("from") is not None else {}),
                  **({"to": arguments["to"]} if arguments.get("to") is not None else {}),
                  # Q20 (2026-11-23): the host names the page and the thing in the user's languages at ingest
                  names=list(arguments.get("names") or []), asks=list(arguments.get("asks") or []))
    reason = uncounted(record)
    record.update(counts_as_checked=reason is None, **({"not_counted": reason} if reason else {}))
    return record


def locate(plan: dict, target: dict):
    block_id, anchor_id = target.get("block_id"), target.get("anchor_id")
    if bool(block_id) == bool(anchor_id):
        raise ValueError("A fact target needs exactly one block_id or anchor_id")
    for day in plan.get("days", []):
        if day["date"] != target.get("date"):
            continue
        if anchor_id:
            for anchor in day["anchors"]:
                if anchor["id"] == anchor_id:
                    return day, anchor["subject"], anchor, anchor.get("place"), anchor.get("destination")
        for candidate in day["plans"]:
            for track in candidate["tracks"]:
                for position, block in enumerate(track["blocks"]):
                    if block["id"] == block_id:
                        origin = block.get("origin") or (track["blocks"][position - 1].get("place") if position else None)
                        return day, track["subject"], block, origin, block.get("destination") or block.get("place")
    raise ValueError("Fact target is absent from this plan or date")


def snapshot(plan: dict, target: dict) -> dict:
    day, subject, node, origin, destination = locate(plan, target)
    places = {place["id"]: place for place in plan["places"]}
    related = {origin, destination, node.get("place")} - {None}
    return dict(date=day["date"], subject=sorted(subject), block_id=target.get("block_id"), anchor_id=target.get("anchor_id"),
                node={key: value for key, value in node.items() if key != "evidence_ids"},
                places={place_id: {key: places[place_id].get(key) for key in ("id", "name_local", "coords", "transit_id")}
                        for place_id in sorted(related)})


def request_for(plan: dict, target: dict) -> tuple[str, dict]:
    day, subject, node, origin, destination = locate(plan, target)
    if target.get("place_id", node.get("place")) != node.get("place"):
        raise ValueError("Fact target branch does not match the planned branch")
    places = {place["id"]: place for place in plan["places"]}
    fact = target["fact"]
    if fact == "weather":
        place = places.get(node.get("place"))
        if not place or not place.get("coords"):
            raise ValueError("Weather verification needs the exact planned branch coordinates")
        return "weather", dict(place={"name": place["name_local"], "lat": place["coords"][0], "lon": place["coords"][1]}, date=day["date"])
    if fact not in ("timetable", "hard_node"):
        raise ValueError("No configured first-hand provider can verify this fact")
    if (fact == "hard_node") != bool(target.get("anchor_id")) or (fact == "timetable" and node.get("kind") != "travel"):
        raise ValueError("The requested fact does not apply to this plan object")

    def location(place_id):
        place = places.get(place_id)
        if not place:
            raise ValueError("Timetable verification needs both planned route endpoints")
        if place.get("transit_id"):
            return place["transit_id"]
        if place.get("coords"):
            return ",".join(str(coordinate) for coordinate in place["coords"])
        raise ValueError("Timetable endpoints need exact coordinates or transit_id; branch names alone are ambiguous")

    instant = local_instant(day["date"], node.get("start") or node["time"], plan["timezone"])
    if instant is None:
        raise ValueError("The planned local time is ambiguous or nonexistent")
    return "transit", dict(origin=location(origin), destination=location(destination), when=instant.isoformat(),
                           arrive_by=False, limit=5)


WEB_TARGET_TYPES = {"opening_hours": "opening_hours", "ticket_applicability": "rule"}


def supports(plan: dict, target: dict, kind: str, value) -> bool:
    day, subject, node, origin, destination = locate(plan, target)
    if kind == "web_evidence" and target["fact"] in WEB_TARGET_TYPES:
        return (isinstance(value, dict) and value.get("type") == WEB_TARGET_TYPES[target["fact"]]
                and value.get("read_from", "page") == "page"
                and bool(value.get("counts_as_checked"))
                and not value.get("stale") and not value.get("synthetic")
                and value.get("date") == day["date"]
                and value.get("place_id") == node.get("place"))
    if kind == "weather" and target["fact"] == "weather":
        place = next(place for place in plan["places"] if place["id"] == node["place"])
        return (isinstance(value, dict) and value.get("date") == day["date"] and bool(value.get("hourly"))
                and value.get("latitude") == place["coords"][0] and value.get("longitude") == place["coords"][1])
    if kind != "transit" or target["fact"] not in ("timetable", "hard_node"):
        return False
    start = local_instant(day["date"], node.get("start") or node["time"], plan["timezone"])
    end = local_instant(day["date"], node["end"], plan["timezone"]) if node.get("end") else None
    for itinerary in value:
        legs = getattr(itinerary, "legs", [])
        transit = [leg for leg in legs if leg.mode != "walk"]
        if not transit or any(leg.extra.get("cancelled") for leg in legs):
            continue
        mode = node.get("mode")
        if mode and not any(leg.mode == mode or mode == "rail" and "rail" in leg.mode for leg in transit):
            continue
        if node.get("line") and not any(leg.line == node["line"] for leg in transit):
            continue
        if itinerary.depart == start and (end is None or itinerary.arrive <= end):
            return True
    return False


def outdoor(block: dict, place: dict | None) -> bool:
    return bool(place and block["kind"] in ("visit", "flex", "reserve") and
                (place.get("rain_ok") is False or place.get("rain_ok") is not True and place["kind"] in ("park", "view", "viewpoint", "hiking")))


OPENING_HOURS_REMEDY_REASON = (
    "No opening-hours provider is configured for this exact branch; read the venue's official page "
    "and call query(kind='web_evidence', arguments=record.arguments) with target copied verbatim, then commit again."
)
TICKET_APPLICABILITY_REMEDY_REASON = (
    "No ticket-applicability provider is configured; read the official ticket or pass rules page "
    "and call query(kind='web_evidence', arguments=record.arguments) with target copied verbatim, then commit again."
)


def opening_hours_target(block_id: str, date: str, *, place_id: str | None = None, draft_id: str | None = None) -> dict:
    """Canonical target dict for verifying a planned block's opening_hours via web_evidence."""
    return dict(
        block_id=block_id,
        date=date,
        fact="opening_hours",
        **({"place_id": place_id} if place_id else {}),
        **({"draft_id": draft_id} if draft_id else {}),
    )


def opening_hours_record(target: dict) -> dict:
    """Copyable query(kind='web_evidence') call shape with target filled verbatim for unverified opening_hours."""
    date = target.get("date")
    return dict(
        kind="web_evidence",
        arguments=dict(
            type="opening_hours",
            read_from="page",
            url="<official page url>",
            quote="<verbatim hours quote from the official page>",
            claim=f"<opening hours on {date}>" if date else "<opening hours on this date>",
            target=dict(target),
        ),
    )


def ticket_applicability_target(block_id: str, date: str, *, place_id: str | None = None, draft_id: str | None = None) -> dict:
    """Canonical target dict for verifying a bought/booked block's ticket_applicability via web_evidence."""
    return dict(
        block_id=block_id,
        date=date,
        fact="ticket_applicability",
        **({"place_id": place_id} if place_id else {}),
        **({"draft_id": draft_id} if draft_id else {}),
    )


def ticket_applicability_record(target: dict) -> dict:
    """Copyable query(kind='web_evidence') call shape with target filled verbatim for unverified ticket_applicability."""
    date = target.get("date")
    return dict(
        kind="web_evidence",
        arguments=dict(
            type="rule",
            read_from="page",
            url="<official ticket or pass rules url>",
            quote="<verbatim validity/applicability quote from the official page>",
            claim=f"<ticket applies on {date}>" if date else "<ticket applies to this block>",
            target=dict(target),
        ),
    )


def _fold_place(text: str) -> str:
    import re
    import unicodedata

    decomposed = unicodedata.normalize("NFKD", text or "")
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", stripped).strip().casefold()


def opening_hours_place_matches(place_arg: str, plan: dict, target_place_id: str | None) -> bool:
    """Whether an optional `arguments.place` string on opening_hours web_evidence is consistent with
    the targeted block's place (matching its id, name, local name, alias, address, or city/area)."""
    raw = (place_arg or "").strip()
    if not raw:
        return False
    folded = _fold_place(raw)
    places = [p for p in (plan.get("places") or []) if isinstance(p, dict)]
    by_id = {p.get("id"): p for p in places if p.get("id")}
    target_place = by_id.get(target_place_id) if target_place_id else None

    # Explicit match to a DIFFERENT place's id or exact name in the same plan is a contradiction
    for other in places:
        if other.get("id") == target_place_id:
            continue
        other_keys = {_fold_place(str(other.get(k) or "")) for k in ("id", "name", "name_local") if other.get(k)}
        other_keys |= {_fold_place(str(a)) for a in (other.get("aliases") or []) if a}
        other_keys.discard("")
        if folded in other_keys:
            return False

    if target_place is None:
        areas = {_fold_place(str(a)) for a in (plan.get("areas") or []) if a}
        return folded in areas

    direct_values = [
        target_place.get("id"),
        target_place.get("name"),
        target_place.get("name_local"),
        target_place.get("area"),
        *(target_place.get("aliases") or []),
    ]
    direct_folded = [_fold_place(str(v)) for v in direct_values if v]
    if any(folded == cand for cand in direct_folded):
        return True
    # Substring match for venue short names or city names inside name_local/notes
    haystacks = [
        _fold_place(str(target_place.get(k) or ""))
        for k in ("name", "name_local", "area", "notes")
        if target_place.get(k)
    ]
    if len(folded) >= 2 and any(folded in h or (len(h) >= 2 and h in folded) for h in haystacks):
        return True
    # Match city/area via the service's fare_place table (e.g. 'Zurich' == 'Zürich' == 'ZRH' == '苏黎世')
    from tripwright.render import links

    try:
        arg_code = links.fare_place(raw)
    except ValueError:
        arg_code = None
    if arg_code:
        # only the target place's own city: another city of a multi-city plan is a different place (pr45-review R2)
        for area_candidate in [target_place.get("area"), target_place.get("name_local")]:
            if not area_candidate:
                continue
            try:
                if links.fare_place(str(area_candidate)) == arg_code:
                    return True
            except ValueError:
                continue
    return False


def bind_pending_web_evidence(store, owner: str, plan: dict, *, at: str | None = None) -> list[str]:
    """Pin any pre-propose staged web_evidence records (opening_hours / ticket_applicability) whose
    target (block_id, date, place_id) matches this plan. Preserves all verification gates: same block,
    same day, same place, page-read, counted as checked, quote not False, not stale/expired. Once pinned
    to this snapshot, moving or changing the block invalidates it just like post-propose bound evidence."""
    from tripwright.trip import aware

    check_at = at or storage.now()
    bound_ids: list[str] = []
    for record in store.where("evidence", owner, "kind", ["web"]):
        if not record.get("pending_binding") or record.get("binding") is not None:
            continue
        target = record.get("target")
        if not isinstance(target, dict) or not target.get("block_id"):
            continue
        fact = target.get("fact")
        expected_type = WEB_TARGET_TYPES.get(fact)
        if not expected_type:
            continue
        if (record.get("type") != expected_type
                or record.get("read_from", "page") != "page"
                or not bool(record.get("counts_as_checked"))
                or record.get("quote_found") is False
                or fact not in (record.get("facts") or [])):
            continue
        if record.get("stale") or record.get("synthetic") or not record.get("valid_until"):
            continue
        if aware(record["fetched_at"]) > aware(check_at) or aware(record["valid_until"]) <= aware(check_at):
            continue
        try:
            day, _subject, node, _origin, _destination = locate(plan, target)
        except ValueError:
            continue
        if day["date"] != record.get("date"):
            continue
        if record.get("place_id") != node.get("place"):
            continue
        updated = dict(
            record,
            place_id=node.get("place"),
            binding=snapshot(plan, target),
            pending_binding=False,
        )
        store.put("evidence", owner, updated)
        bound_ids.append(record["id"])
    return bound_ids


bind_pending_opening_hours = bind_pending_web_evidence
