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


# --- Route A (PR #48): official URL extraction, verify-checklist denoising, and unbound auto-binding -----------------

_LODGING_PLACE_KINDS = frozenset({
    "lodging", "hotel", "hostel", "accommodation", "guesthouse", "b&b", "bnb", "apartment", "stay",
})


def _norm_url_key(url: str) -> str:
    import re

    return re.sub(r"^https?://(?:www\.)?", "", str(url or "").strip()).split("#")[0].rstrip("/").casefold()


def _norm_host_key(url: str) -> str:
    return (urlsplit(str(url or "").strip()).hostname or "").lower().removeprefix("www.")


def _normalize_candidate_url(raw: str) -> str | None:
    import re
    from tripwright.providers.pages import is_aggregator_host, public_url

    text = str(raw or "").strip()
    if not text or any(ch.isspace() for ch in text):
        return None
    if not re.match(r"^https?://", text, re.I):
        if not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+(?:/[^\s]*)?", text, re.I):
            return None
        tld = text.split("/", 1)[0].rsplit(".", 1)[-1]
        if len(tld) < 2 or not tld.isalpha():
            return None
        text = "https://" + text
    try:
        host, _port = public_url(text)
    except ValueError:
        return None
    if is_aggregator_host(host):
        return None
    return text


def place_official_urls(place: dict | None, *, extra_urls: tuple[str, ...] | list[str] = ()) -> list[tuple[str, str]]:
    """Structured official HTTP(S) URLs on a `Place` in priority order: (role, url) from
    hours_source.url, links[], price.source, and optional verified evidence `extra_urls` — excluding OTAs,
    aggregators, maps, and encyclopedias (D-14)."""
    if not isinstance(place, dict):
        return []
    raw_items: list[tuple[str, str]] = []
    hs = place.get("hours_source")
    if isinstance(hs, dict) and hs.get("url"):
        raw_items.append(("hours", str(hs["url"])))
    for link in place.get("links") or []:
        if isinstance(link, str) and link.strip():
            raw_items.append(("link", link))
    pr = place.get("price")
    if isinstance(pr, dict) and pr.get("source"):
        raw_items.append(("price", str(pr["source"])))
    for extra in extra_urls:
        if isinstance(extra, str) and extra.strip():
            raw_items.append(("evidence", extra))
    seen: set[str] = set()
    out: list[tuple[str, str]] = []
    for role, raw in raw_items:
        url = _normalize_candidate_url(raw)
        if not url:
            continue
        key = _norm_url_key(url)
        if key in seen:
            continue
        seen.add(key)
        out.append((role, url))
    return out


def place_verified_hours_urls(store, owner: str, place_id: str | None, *, at: str | None = None) -> list[str]:
    """Official page URLs from current verified `opening_hours` web_evidence bound to `place_id`."""
    if not place_id:
        return []
    from tripwright.trip import aware

    check_at = at or storage.now()
    urls: list[str] = []
    seen: set[str] = set()
    for rec in store.where("evidence", owner, "kind", ["web"]):
        if (rec.get("type") != "opening_hours" or rec.get("place_id") != place_id
                or rec.get("read_from", "page") != "page" or not rec.get("counts_as_checked")
                or rec.get("quote_found") is not True or rec.get("stale") or rec.get("synthetic")
                or not rec.get("valid_until") or not rec.get("url")):
            continue
        if aware(rec["fetched_at"]) > aware(check_at) or aware(rec["valid_until"]) <= aware(check_at):
            continue
        norm = _normalize_candidate_url(rec["url"])
        if norm and _norm_url_key(norm) not in seen:
            seen.add(_norm_url_key(norm))
            urls.append(norm)
    return urls


def place_has_price_evidence(store, owner: str, place_id: str | None, *, at: str | None = None) -> bool:
    """Whether `place_id` already has current, page-verified ticket-price web_evidence."""
    if not place_id:
        return False
    from tripwright.trip import aware

    check_at = at or storage.now()
    for rec in store.where("evidence", owner, "kind", ["web"]):
        if (rec.get("type") in ("price", "fare") and rec.get("place_id") == place_id
                and "price" in (rec.get("facts") or [])
                and rec.get("read_from", "page") == "page" and bool(rec.get("counts_as_checked"))
                and rec.get("quote_found") is True
                and not rec.get("stale") and not rec.get("synthetic")
                and not str(rec.get("source") or "").startswith("demo:")
                and rec.get("valid_until")
                and aware(rec["fetched_at"]) <= aware(check_at) < aware(rec["valid_until"])):
            return True
    return False


def verify_noise_reason(plan: dict | None, check: dict) -> str | None:
    """Whether an `opening_hours` check is noise that should not appear in `tell_user.verify` (or trigger
    service self-fetch): hotel check-ins, tentative/placeholder venues, and blocks without a place.

    Does NOT alter `checks.evidence_status`, `versions.brought_in`, or `_verifier_gate`: the underlying check stays
    in `checks.unverified` unchanged. Never suppresses non-opening_hours obligations (e.g. `ticket_applicability`)."""
    import re

    record = check.get("record") or {}
    target = (record.get("arguments") or {}).get("target") if isinstance(record, dict) else None
    fact = (target or {}).get("fact")
    if fact is None:
        if not str(check.get("id") or "").endswith(":opening_hours"):
            return None
        parts = str(check.get("id") or "").split(":")
        block_id = parts[2] if len(parts) >= 4 else None
        day_date = parts[1] if len(parts) >= 4 else None
        place_id = (check.get("details") or {}).get("place")
    else:
        if fact != "opening_hours":
            return None
        block_id = target.get("block_id")
        day_date = target.get("date")
        place_id = target.get("place_id")

    if not place_id:
        return "no_place"
    if not isinstance(plan, dict):
        return None
    places = {p.get("id"): p for p in (plan.get("places") or []) if isinstance(p, dict) and p.get("id")}
    place = places.get(place_id)
    if place is None:
        return "no_place"

    block = None
    if block_id and day_date:
        try:
            _day, _subj, block, _orig, _dest = locate(plan, dict(block_id=block_id, date=day_date))
        except ValueError:
            block = None

    pkind = str(place.get("kind") or "").strip().casefold()
    btext = str((block or {}).get("text") or "")
    pname = f"{place.get('name') or ''} {place.get('name_local') or ''}"
    if pkind in _LODGING_PLACE_KINDS or re.search(
        r"入住|退房|办入住|寄存行李|放行李|\bcheck[\s-]?in\b|\bcheck[\s-]?out\b|\bdrop\s+luggage\b", btext, re.I,
    ):
        return "lodging_or_checkin"
    if re.search(r"待定|候选|暂定|待确认|未定|待选|备选|\b(?:tbd|tba|tentative|placeholder|candidate|option)\b", pname, re.I):
        return "tentative_place"
    if not place_official_urls(place):
        if (re.search(r"或|\bor\b|首选", pname, re.I)
                or re.fullmatch(r"(?:ski(?:[-_ ]?(?:area|resort|day))?|placeholder|tbd|dinner|lunch|meal|food|restaurant)",
                                str(place_id), re.I)):
            return "placeholder_no_url"
    return None


def _venue_tokens(text: str, areas: set[str]) -> set[str]:
    import re

    generic = {"hotel", "station", "center", "centre", "bahnhof", "stadt", "city", "area", "park", "hall", "halle",
               "cable", "car", "bahn", "lift", "gym", "club", "info", "page", "hours", "times"}
    tokens = {tok for tok in re.findall(r"[^\W\d_]{3,}", _fold_place(text), re.UNICODE) if tok not in generic}
    return {tok for tok in tokens if tok not in areas}


def _venue_name_matches(raw_place: str, place: dict, areas: set[str]) -> bool:
    folded = _fold_place(raw_place)
    if not folded or folded in areas:
        return False
    direct = [place.get("id"), place.get("name"), place.get("name_local"), *(place.get("aliases") or [])]
    direct_folded = [_fold_place(str(v)) for v in direct if v]
    if any(folded == cand for cand in direct_folded):
        return True
    # Substring match against venue names (excluding area-only matches already rejected above)
    if len(folded) >= 4 and any(folded in cand or (len(cand) >= 4 and cand in folded) for cand in direct_folded):
        return True
    arg_toks = _venue_tokens(raw_place, areas)
    place_toks = _venue_tokens(" ".join(str(v) for v in direct if v), areas)
    if not arg_toks or not place_toks:
        return False
    if arg_toks & place_toks:
        return True
    # Compound German venue stems (e.g. "hafelekarbahn" <-> "hafelekar", "untersbergbahn" <-> "untersberg")
    return any(
        (len(a) >= 5 and len(b) >= 5 and (a.startswith(b) or b.startswith(a)))
        for a in arg_toks for b in place_toks
    )


def match_unbound_evidence_place(record: dict, plan: dict, *, allow_host_match: bool = False) -> str | None:
    """Deterministically match an unbound `web_evidence` record to a single `Place` in `plan`, or None if
    missing or ambiguous. Uses non-guessing signals in priority order:
      1. Explicit `place.hours_source.evidence_id == record['id']`;
      2. Explicit `record['place']` uniquely matching ONE venue in `plan` (never a city/area name alone);
      3. Exact normalized `record['url']` uniquely matching ONE place's structured URL;
      4. (When `allow_host_match=True`, for verified venue prices) Unique non-aggregator hostname match to ONE
         non-lodging place's structured URL."""
    from tripwright.providers.pages import is_aggregator_host

    places = [p for p in (plan.get("places") or []) if isinstance(p, dict) and p.get("id")]
    if not places:
        return None
    ev_id = record.get("id")
    # 1. Explicit hours_source.evidence_id pointer
    if ev_id:
        by_ref = [p["id"] for p in places if isinstance(p.get("hours_source"), dict) and p["hours_source"].get("evidence_id") == ev_id]
        if len(by_ref) == 1:
            return by_ref[0]
    # 2. Explicit arguments.place venue match (strictly unique, never city/area alone)
    areas = {_fold_place(str(a)) for a in (plan.get("areas") or []) if a}
    areas |= {_fold_place(str(p.get("area"))) for p in places if p.get("area")}
    areas.discard("")
    raw_place = record.get("place")
    if isinstance(raw_place, str) and raw_place.strip():
        matched = [p["id"] for p in places if _venue_name_matches(raw_place, p, areas)]
        if len(matched) == 1:
            return matched[0]
        if len(matched) > 1:
            return None  # ambiguous across multiple venues in this plan
    # 3. Exact normalized URL uniquely listed on one place
    rec_url = _norm_url_key(record.get("url") or "")
    if rec_url:
        by_url = [
            p["id"] for p in places
            if any(_norm_url_key(u) == rec_url for _, u in place_official_urls(p))
        ]
        if len(by_url) == 1:
            return by_url[0]
    # 4. Unique non-aggregator venue hostname for verified ticket prices (e.g. /betriebszeiten/ vs /preise/)
    if allow_host_match and record.get("url") and not is_aggregator_host(record["url"]):
        rec_host = _norm_host_key(record["url"])
        if rec_host:
            by_host = [
                p["id"] for p in places
                if str(p.get("kind") or "").strip().casefold() not in _LODGING_PLACE_KINDS
                and any(_norm_host_key(u) == rec_host for _, u in place_official_urls(p))
            ]
            if len(by_host) == 1:
                return by_host[0]
    return None


def bind_unbound_web_evidence(store, owner: str, plan: dict, *, at: str | None = None) -> list[str]:
    """Route A (Alpha): automatically bind unbound `opening_hours` and page-verified venue `price`/`fare`
    web_evidence records (recorded without `target`, quote verified on the fetched page) to matching
    places/blocks of `plan` on propose/commit.

    Preserves every verification gate: page-read, `counts_as_checked=True`, `quote_found is True`, unexpired,
    unique venue match, date/season/weekday coverage for each block's date, and snapshot-pinned binding."""
    from tripwright.providers.pages import hours_text_covers_date, hours_text_is_recurring_for_date, is_fare_results_url
    from tripwright.trip import aware

    check_at = at or storage.now()
    existing_web = list(store.where("evidence", owner, "kind", ["web"]))
    # Index already-bound opening_hours records to avoid creating duplicates on repeated propose/commit calls
    bound_keys: set[tuple[str, str, str]] = set()
    for rec in existing_web:
        if (rec.get("type") == "opening_hours" and rec.get("binding") is not None
                and rec.get("read_from", "page") == "page" and rec.get("counts_as_checked")
                and rec.get("quote_found") is not False and "opening_hours" in (rec.get("facts") or [])
                and not rec.get("stale") and not rec.get("synthetic") and rec.get("valid_until")
                and aware(rec["fetched_at"]) <= aware(check_at) < aware(rec["valid_until"])):
            target = rec.get("target") or {}
            if target.get("block_id") and rec.get("date") and rec.get("place_id"):
                bound_keys.add((rec["date"], target["block_id"], storage.encode(rec["binding"])))

    # Collect visit/meal blocks grouped by place_id
    blocks_by_place: dict[str, list[tuple[str, dict]]] = {}
    for day in plan.get("days") or []:
        day_date = day.get("date")
        for option in day.get("plans") or []:
            for track in option.get("tracks") or []:
                for block in track.get("blocks") or []:
                    if block.get("kind") in ("visit", "meal") and block.get("place"):
                        blocks_by_place.setdefault(block["place"], []).append((day_date, block))

    places_by_id = {p.get("id"): p for p in (plan.get("places") or []) if isinstance(p, dict) and p.get("id")}
    bound_ids: list[str] = []
    for record in existing_web:
        if record.get("binding") is not None or record.get("target") is not None or record.get("pending_binding"):
            continue
        kind = record.get("type")
        if kind not in ("opening_hours", "price", "fare"):
            continue
        if (record.get("read_from", "page") != "page"
                or not bool(record.get("counts_as_checked"))
                or record.get("quote_found") is not True):
            continue
        if kind == "fare" and is_fare_results_url(record.get("url")):
            continue
        if (record.get("stale") or record.get("synthetic")
                or str(record.get("source") or "").startswith("demo:")
                or not record.get("valid_until")):
            continue
        if aware(record["fetched_at"]) > aware(check_at) or aware(record["valid_until"]) <= aware(check_at):
            continue
        matched_pid = match_unbound_evidence_place(record, plan, allow_host_match=(kind in ("price", "fare")))
        if not matched_pid:
            continue
        if kind in ("price", "fare"):
            matched_place = places_by_id.get(matched_pid) or {}
            if kind == "fare" and str(matched_place.get("kind") or "").strip().casefold() in _LODGING_PLACE_KINDS:
                continue
            facts = list(dict.fromkeys([*(record.get("facts") or []), "price"]))
            if record.get("place_id") != matched_pid or facts != (record.get("facts") or []):
                updated = dict(record, place_id=matched_pid, facts=facts)
                store.put("evidence", owner, updated)
                bound_ids.append(record["id"])
            continue
        # opening_hours: create snapshot-pinned bound record per matching block whose date the quote covers
        for day_date, block in blocks_by_place.get(matched_pid, []):
            quote = str(record.get("quote") or "")
            if not hours_text_covers_date(quote, day_date):
                continue
            rec_date = record.get("date")
            if rec_date and rec_date != day_date and not hours_text_is_recurring_for_date(quote, day_date):
                continue
            target = opening_hours_target(block["id"], day_date, place_id=matched_pid)
            snap = snapshot(plan, target)
            bkey = (day_date, block["id"], storage.encode(snap))
            if bkey in bound_keys:
                continue
            bound_rec = dict(
                record,
                id=identifier("EV"),
                date=day_date,
                place_id=matched_pid,
                facts=["opening_hours"],
                target=target,
                binding=snap,
                auto_bound_from=record["id"],
                notes=[*(record.get("notes") or []), f"Auto-bound from {record['id']} to block {block['id']} on {day_date}."],
            )
            store.put("evidence", owner, bound_rec, insert=True)
            bound_keys.add(bkey)
            bound_ids.append(bound_rec["id"])
    return bound_ids


def bind_web_evidence_for_plan(store, owner: str, plan: dict, *, at: str | None = None) -> list[str]:
    """Single entry point for plan-side web_evidence binding: runs pre-propose staged bindings and
    Route A (Alpha) unbound place-matched bindings."""
    return bind_pending_web_evidence(store, owner, plan, at=at) + bind_unbound_web_evidence(store, owner, plan, at=at)
