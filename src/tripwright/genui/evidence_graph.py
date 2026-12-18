"""Deterministic requirement & evidence knowledge graph builder (R-12 / D-09).

Transforms a committed trip snapshot (items, decisions, days/blocks, bookings/fares,
evidence, pending_checks, usages) into a clean user-facing knowledge graph:
- nodes: requirement | plan_item | evidence | pending
- edges: satisfies | backed_by | unverified_gap
- summary: verified_ratio, open_gaps, requirement satisfaction counts

Explicitly strips AI intermediate reasoning, price-comparison drafts, tool traces,
and debug monologue so travelers see clear provenance and open verification gaps.
"""
from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

_AI_PROCESS_TOP_KEYS: frozenset[str] = frozenset({
    "ai_scratch", "reasoning_trace", "intermediate_comparisons",
    "price_comparison_drafts", "tool_calls", "raw_prompts",
    "debug_notes", "agent_monologue", "draft_steps", "chain_of_thought",
})

_STRIPPED_KINDS: frozenset[str] = frozenset({
    "scratch", "reasoning", "draft_compare", "debug", "setting", "monologue", "tool_trace",
})

_STRIPPED_BASES: frozenset[str] = frozenset({
    "agent_scratch", "reasoning_draft", "intermediate_compare", "debug",
})


def _safe_url(raw: Any) -> str | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    parsed = urlparse(raw.strip())
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return None
    return raw.strip()


def _is_ai_noise(record: Any) -> bool:
    if not isinstance(record, dict):
        return True
    if record.get("internal") is True or record.get("ai_process") is True or record.get("debug") is True:
        return True
    kind = str(record.get("kind") or "").strip().casefold()
    if kind in _STRIPPED_KINDS:
        return True
    source = record.get("source")
    if isinstance(source, dict):
        basis = str(source.get("basis") or "").strip().casefold()
        if basis in _STRIPPED_BASES:
            return True
    return False


def build_evidence_graph(trip_snapshot: dict[str, Any]) -> dict[str, Any]:
    """Deterministically build a user-facing requirement/evidence graph, stripping AI process noise."""
    snapshot = trip_snapshot if isinstance(trip_snapshot, dict) else {}
    stripped_count = 0

    for key in _AI_PROCESS_TOP_KEYS:
        val = snapshot.get(key)
        if isinstance(val, list):
            stripped_count += len(val)
        elif val:
            stripped_count += 1

    nodes: list[dict[str, Any]] = []
    node_by_id: dict[str, dict[str, Any]] = {}
    edges: list[dict[str, Any]] = []
    edge_keys: set[tuple[str, str, str]] = set()

    def add_node(node: dict[str, Any]) -> None:
        nid = str(node["id"])
        if nid not in node_by_id:
            node_by_id[nid] = node
            nodes.append(node)

    def add_edge(source: str, target: str, relation: str, *, label: str | None = None) -> None:
        if source not in node_by_id or target not in node_by_id:
            return
        key = (source, target, relation)
        if key in edge_keys:
            return
        edge_keys.add(key)
        entry: dict[str, Any] = {"source": source, "target": target, "relation": relation}
        if label:
            entry["label"] = label
        edges.append(entry)

    # 1. Requirements: active items + active decisions.
    req_hints: dict[str, set[str]] = {}
    for item in snapshot.get("items") or []:
        if _is_ai_noise(item):
            stripped_count += 1
            continue
        if item.get("status") in ("superseded", "expired"):
            continue
        rid = str(item.get("id") or f"req-{len(nodes) + 1}")
        add_node({
            "id": rid,
            "kind": "requirement",
            "subtype": str(item.get("kind") or "preference"),
            "label": str(item.get("text") or item.get("key") or rid),
            "key": str(item.get("key") or ""),
            "strength": str(item.get("strength") or "prefer"),
            "quote": item.get("quote"),
            "status": "open",
        })
        hints: set[str] = set()
        for bid in item.get("block_ids") or item.get("satisfied_by") or ():
            hints.add(str(bid))
        if item.get("key"):
            hints.add(str(item["key"]).casefold())
        req_hints[rid] = hints

    for dec in snapshot.get("decisions") or []:
        if _is_ai_noise(dec):
            stripped_count += 1
            continue
        if dec.get("status") in ("superseded", "expired"):
            continue
        did = str(dec.get("id") or f"dec-{len(nodes) + 1}")
        question = str(dec.get("question") or "").strip()
        choice = str(dec.get("choice") or "").strip()
        label = f"{question} -> {choice}" if question and choice else (question or choice or did)
        add_node({
            "id": did,
            "kind": "requirement",
            "subtype": "decision",
            "label": label,
            "strength": "must" if dec.get("must") else "decided",
            "decided_by": str(dec.get("decided_by") or "user"),
            "status": "satisfied" if choice else "open",
        })
        locked: set[str] = set()
        for path in (dec.get("locked_paths") or {}):
            if isinstance(path, str) and path.startswith("/blocks/"):
                locked.add(path.removeprefix("/blocks/"))
        req_hints[did] = locked

    # 2. Evidence nodes (verified vs stale/uncounted).
    evidence_links: list[tuple[str, str]] = []  # (target_ref, evidence_id)
    verified_ev_count = 0
    stale_ev_count = 0
    total_ev_count = 0

    for ev in snapshot.get("evidence") or []:
        if _is_ai_noise(ev):
            stripped_count += 1
            continue
        if ev.get("synthetic") is True:
            stripped_count += 1
            continue
        eid = str(ev.get("id") or f"ev-{len(nodes) + 1}")
        counts = bool(ev.get("counts_as_checked", True)) and ev.get("read_from") != "search_snippet" and ev.get("quote_found") is not False
        stale = bool(ev.get("stale", False))
        verified = counts and not stale
        total_ev_count += 1
        if verified:
            verified_ev_count += 1
        if stale:
            stale_ev_count += 1
        add_node({
            "id": eid,
            "kind": "evidence",
            "subtype": str(ev.get("type") or ev.get("kind") or "web"),
            "label": str(ev.get("claim") or ev.get("quote") or ev.get("source") or eid),
            "source": str(ev.get("source") or ""),
            "url": _safe_url(ev.get("url")),
            "quote": ev.get("quote"),
            "fetched_at": ev.get("fetched_at"),
            "valid_until": ev.get("valid_until"),
            "verified": verified,
            "stale": stale,
            "not_counted": ev.get("not_counted"),
        })
        target = ev.get("target")
        if isinstance(target, dict):
            for field_name in ("block_id", "place_id", "fare_id", "anchor_id"):
                if target.get(field_name):
                    evidence_links.append((str(target[field_name]), eid))
        if ev.get("place_id"):
            evidence_links.append((str(ev["place_id"]), eid))
        for linked in ev.get("linked_ids") or ():
            evidence_links.append((str(linked), eid))

    # 3. Plan items: days/blocks + bookings/fares + places.
    plan = snapshot.get("plan") if isinstance(snapshot.get("plan"), dict) else snapshot
    places_by_id: dict[str, dict[str, Any]] = {
        str(p["id"]): p for p in (plan.get("places") or []) if isinstance(p, dict) and p.get("id")
    }
    fares_by_id: dict[str, dict[str, Any]] = {}
    for booking in plan.get("bookings") or []:
        if not isinstance(booking, dict):
            continue
        for fare in booking.get("fares") or []:
            if isinstance(fare, dict) and fare.get("id"):
                fares_by_id[str(fare["id"])] = fare

    plan_item_ids: list[str] = []
    block_place_map: dict[str, str] = {}

    def register_block(block: dict[str, Any], day_date: str | None) -> None:
        if _is_ai_noise(block):
            return
        bid = str(block.get("id") or f"blk-{len(nodes) + 1}")
        place_id = block.get("place")
        place = places_by_id.get(str(place_id)) if place_id else None
        title = (
            (place.get("name") or place.get("name_local")) if place else None
        ) or block.get("text") or block.get("kind") or bid
        certainty = str(block.get("certainty") or "estimated")
        add_node({
            "id": bid,
            "kind": "plan_item",
            "subtype": str(block.get("kind") or "visit"),
            "label": str(title),
            "date": day_date,
            "place_id": str(place_id) if place_id else None,
            "certainty": certainty,
            "verified": False,
        })
        plan_item_ids.append(bid)
        if place_id:
            block_place_map[bid] = str(place_id)
        for eid in block.get("evidence_ids") or ():
            evidence_links.append((bid, str(eid)))
        if place and isinstance(place.get("hours_source"), dict) and place["hours_source"].get("evidence_id"):
            evidence_links.append((bid, str(place["hours_source"]["evidence_id"])))
        fare_id = block.get("fare")
        if fare_id and str(fare_id) in fares_by_id and fares_by_id[str(fare_id)].get("evidence_id"):
            evidence_links.append((bid, str(fares_by_id[str(fare_id)]["evidence_id"])))

    days = plan.get("days") or []
    for day in days:
        if not isinstance(day, dict):
            continue
        ddate = str(day.get("date") or "") or None
        if day.get("blocks"):
            for blk in day["blocks"]:
                if isinstance(blk, dict):
                    register_block(blk, ddate)
        for p_opt in (day.get("plans") or [])[:1]:
            if not isinstance(p_opt, dict):
                continue
            for track in p_opt.get("tracks") or []:
                if not isinstance(track, dict):
                    continue
                for blk in track.get("blocks") or []:
                    if isinstance(blk, dict):
                        register_block(blk, ddate)
    for blk in snapshot.get("blocks") or []:
        if isinstance(blk, dict):
            register_block(blk, str(blk.get("date") or "") or None)

    for booking in plan.get("bookings") or []:
        if not isinstance(booking, dict) or not booking.get("id"):
            continue
        bk_id = str(booking["id"])
        add_node({
            "id": bk_id,
            "kind": "plan_item",
            "subtype": f"booking:{booking.get('kind') or 'ticket'}",
            "label": str(booking.get("what") or bk_id),
            "date": str(booking.get("date") or "") or None,
            "place_id": str(booking["place"]) if booking.get("place") else None,
            "certainty": "fixed" if booking.get("status") in ("bought", "booked") else "estimated",
            "verified": False,
        })
        plan_item_ids.append(bk_id)
        for fare in booking.get("fares") or []:
            if isinstance(fare, dict) and fare.get("evidence_id"):
                evidence_links.append((bk_id, str(fare["evidence_id"])))

    # 4. Wire plan_item --backed_by--> evidence edges and mark verified items.
    place_to_blocks: dict[str, list[str]] = {}
    for bid, pid in block_place_map.items():
        place_to_blocks.setdefault(pid, []).append(bid)

    for target_ref, eid in evidence_links:
        if eid not in node_by_id:
            continue
        ev_node = node_by_id[eid]
        targets = [target_ref] if target_ref in node_by_id else place_to_blocks.get(target_ref, [])
        for tid in targets:
            if node_by_id[tid]["kind"] != "plan_item":
                continue
            if ev_node.get("verified"):
                add_edge(tid, eid, "backed_by", label="verified")
                node_by_id[tid]["verified"] = True
            else:
                add_edge(tid, eid, "backed_by", label="stale" if ev_node.get("stale") else "uncounted")

    # 5. Wire plan_item --satisfies--> requirement edges (usages + explicit links + key match).
    for usage in snapshot.get("usages") or []:
        if not isinstance(usage, dict):
            continue
        iid = str(usage.get("item_id") or "")
        status = str(usage.get("status") or "")
        if iid not in node_by_id:
            continue
        if status in ("used", "host_reported"):
            matched_any = False
            for bid in usage.get("block_ids") or ():
                if str(bid) in node_by_id:
                    add_edge(str(bid), iid, "satisfies")
                    matched_any = True
            if matched_any or not usage.get("block_ids"):
                node_by_id[iid]["status"] = "satisfied"
        elif status == "traded_off":
            node_by_id[iid]["status"] = "traded_off"

    for rid, hints in req_hints.items():
        if rid not in node_by_id:
            continue
        for pid in plan_item_ids:
            pnode = node_by_id[pid]
            p_hay = f"{pid} {pnode.get('place_id') or ''} {pnode['label']}".casefold()
            if pid in hints or (pnode.get("place_id") and pnode["place_id"] in hints) or any(
                len(h) >= 3 and h in p_hay for h in hints if h not in node_by_id
            ):
                add_edge(pid, rid, "satisfies")
                node_by_id[rid]["status"] = "satisfied"

    # 6. Pending checks & unverified gaps.
    for pchk in snapshot.get("pending_checks") or []:
        if _is_ai_noise(pchk):
            stripped_count += 1
            continue
        if pchk.get("status") in ("closed", "satisfied", "resolved", "superseded"):
            continue
        cid = str(pchk.get("id") or f"gap-{len(nodes) + 1}")
        add_node({
            "id": cid,
            "kind": "pending",
            "subtype": "pending_check",
            "label": str(pchk.get("text") or pchk.get("question") or cid),
            "due_at": pchk.get("due_at"),
            "consequence": pchk.get("consequence"),
            "status": "open",
        })
        target = pchk.get("target")
        linked = False
        if isinstance(target, dict):
            for k in ("block_id", "booking_id", "item_id", "place_id"):
                ref = target.get(k)
                if ref and str(ref) in node_by_id:
                    add_edge(str(ref), cid, "unverified_gap")
                    linked = True
                elif ref and str(ref) in place_to_blocks:
                    for bid in place_to_blocks[str(ref)]:
                        add_edge(bid, cid, "unverified_gap")
                        linked = True
        elif isinstance(target, str) and target in node_by_id:
            add_edge(target, cid, "unverified_gap")
            linked = True
        if not linked and plan_item_ids:
            add_edge(plan_item_ids[0], cid, "unverified_gap")

    # Synthesize gap edges for plan items backed only by stale/uncounted evidence or marked certainty=unknown.
    for pid in plan_item_ids:
        pnode = node_by_id[pid]
        has_gap = any(e["source"] == pid and e["relation"] == "unverified_gap" for e in edges)
        if not pnode["verified"] and pnode.get("certainty") == "unknown" and not has_gap:
            gid = f"gap-{pid}"
            add_node({
                "id": gid,
                "kind": "pending",
                "subtype": "unverified_item",
                "label": f"待核实：{pnode['label']}",
                "status": "open",
            })
            add_edge(pid, gid, "unverified_gap")

    req_nodes = [n for n in nodes if n["kind"] == "requirement"]
    plan_nodes = [n for n in nodes if n["kind"] == "plan_item"]
    pending_nodes = [n for n in nodes if n["kind"] == "pending"]

    satisfied_reqs = sum(1 for n in req_nodes if n.get("status") == "satisfied")
    verified_items = sum(1 for n in plan_nodes if n.get("verified"))
    open_gaps = len(pending_nodes)

    if plan_nodes:
        verified_ratio = round(verified_items / len(plan_nodes), 4)
    elif total_ev_count + open_gaps > 0:
        verified_ratio = round(verified_ev_count / (total_ev_count + open_gaps), 4)
    else:
        verified_ratio = 1.0

    return {
        "schemaVersion": "evidence-graph/v1",
        "hideAiProcess": True,
        "nodes": nodes,
        "edges": edges,
        "summary": {
            "total_requirements": len(req_nodes),
            "satisfied_requirements": satisfied_reqs,
            "unsatisfied_requirements": len(req_nodes) - satisfied_reqs,
            "total_plan_items": len(plan_nodes),
            "verified_items": verified_items,
            "unverified_items": len(plan_nodes) - verified_items,
            "total_evidence": total_ev_count,
            "verified_evidence": verified_ev_count,
            "stale_evidence": stale_ev_count,
            "open_gaps": open_gaps,
            "verified_ratio": verified_ratio,
            "stripped_process_count": stripped_count,
        },
    }
