"""Thin MCP-adapter bridge for propose(canvases), commit/sync subpages, restore_version, and state(view='canvases').

Keeps adapters/mcp.py <= 25 diff lines and avoids touching hot-zone files
(service.py / storage.py) while automatically using Store('canvases') once available.
"""
from __future__ import annotations

import json
import threading
from typing import Any

from tripwright import storage
from tripwright.genui.compiler import CanvasGuardError, CompiledPage, compile_pagedoc
from tripwright.genui.guard import PriceLedger
from tripwright.genui.schema import PageDoc
from tripwright.guidance import GuidancePack, GuidanceRouter, TopicTracker, load_pack
from tripwright.ports.storage import ALL_TABLES, StoragePort

_FAILURE_LOCK = threading.Lock()
_CONSECUTIVE_FAILURES: dict[tuple[str, str, str], int] = {}


def _is_canvases_storage_port(store: Any) -> bool:
    """Return True if store natively handles the 'canvases' table via StoragePort (SQLiteStore / PostgresStore)."""
    if "canvases" in getattr(storage, "TABLES", ()):
        return True
    if isinstance(store, StoragePort):
        return True
    if hasattr(store, "all") and hasattr(store, "put") and getattr(store, "backend_name", None) in ("sqlite", "postgres"):
        return True
    if "canvases" in getattr(store, "tables", ()):
        return True
    return False


def _ensure_canvases_table(store: Any) -> bool:
    """Return True if store natively supports 'canvases' table, else ensure legacy SQLite sidecar table."""
    if _is_canvases_storage_port(store):
        return True
    conn = getattr(store, "connection", None)
    lock = getattr(store, "lock", None)
    if conn is None:
        raise RuntimeError(f"Store {type(store).__name__} does not support canvases persistence")
    ddl = (
        "CREATE TABLE IF NOT EXISTS canvases ("
        "owner TEXT NOT NULL, id TEXT NOT NULL, payload TEXT NOT NULL, "
        "PRIMARY KEY (owner, id))"
    )
    if lock is not None:
        with lock:
            conn.execute(ddl)
            conn.commit()
    else:
        conn.execute(ddl)
        conn.commit()
    return False


def _load_canvases(store: Any, owner: str) -> list[dict[str, Any]]:
    """Strictly read-only canvas loader (never runs DDL so readOnlyHint=True tools mutate zero bytes)."""
    if _is_canvases_storage_port(store):
        return list(store.all("canvases", owner))
    conn = getattr(store, "connection", None)
    lock = getattr(store, "lock", None)
    if conn is None:
        return []
    exists_sql = "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'canvases'"
    query = "SELECT payload FROM canvases WHERE owner = ? ORDER BY rowid ASC"
    if lock is not None:
        with lock:
            if not conn.execute(exists_sql).fetchone():
                return []
            rows = conn.execute(query, (owner,)).fetchall()
    else:
        if not conn.execute(exists_sql).fetchone():
            return []
        rows = conn.execute(query, (owner,)).fetchall()
    return [json.loads(row[0]) for row in rows]


def _save_canvas(store: Any, owner: str, record: dict[str, Any]) -> None:
    if _ensure_canvases_table(store):
        store.put("canvases", owner, record)
        return
    conn = getattr(store, "connection", None)
    lock = getattr(store, "lock", None)
    if conn is None:
        raise RuntimeError(f"Store {type(store).__name__} does not support canvases persistence")
    payload = storage.encode(record)
    sql = "INSERT OR REPLACE INTO canvases (owner, id, payload) VALUES (?, ?, ?)"
    if lock is not None:
        with lock:
            conn.execute(sql, (owner, record["id"], payload))
            conn.commit()
    else:
        conn.execute(sql, (owner, record["id"], payload))
        conn.commit()


def _record_kind(rec: dict[str, Any]) -> str:
    kind = rec.get("record_kind")
    if isinstance(kind, str):
        return kind
    rid = str(rec.get("id") or "")
    if rid.startswith("__tw_topic__:"):
        return "topic_tracker"
    if rid.startswith("cvdraft:"):
        return "draft"
    if rid.startswith("cvhist:"):
        return "history"
    return "live"


def _live_records(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [r for r in records if _record_kind(r) == "live"]


def _trip_snapshot_from_service(service: Any, owner: str) -> tuple[str, dict[str, Any]]:
    current = service.versions.current(owner)
    plan = current.get("plan") or {}
    trip_id = service.current_trip(owner) or plan.get("id") or "trip"
    snapshot = {
        "trip_id": trip_id,
        "plan": plan,
        "items": service.store.all("items", owner),
        "decisions": service.store.all("decisions", owner),
        "evidence": service.store.all("evidence", owner),
        "pending_checks": service.store.all("pending_checks", owner),
    }
    return str(trip_id), snapshot


def _published_subpages(store: Any, owner: str, trip_id: str | None) -> dict[str, dict[str, Any]]:
    if not trip_id:
        return {}
    try:
        share = store.get("share", owner, trip_id)
    except ValueError:
        return {}
    if not share or share.get("status") != "published":
        return {}
    return {entry["slug"]: entry for entry in share.get("subpages") or []
            if entry.get("slug") and entry.get("spec_hash") and entry.get("url") and entry.get("published", True)}


def _subpage_entries(
    store: Any, owner: str, records: list[dict[str, Any]],
    *,
    trip_id: str | None,
    base_url: str | None = None,
) -> list[dict[str, Any]]:
    receipts = _published_subpages(store, owner, trip_id)
    prefix = (base_url.rstrip("/") + "/") if base_url else ""
    out: list[dict[str, Any]] = []
    for rec in _live_records(records):
        if rec.get("status") != "active":
            continue
        if trip_id and rec.get("trip_id") not in (None, trip_id):
            continue
        slug = rec["slug"]
        planned_url = f"{prefix}{slug}.html"
        receipt = receipts.get(slug)
        published = bool(receipt and rec.get("public_share") and receipt["spec_hash"] == rec.get("spec_hash"))
        pin_nav = bool(rec.get("pin_nav", True))
        out.append({
            "slug": slug,
            "kind": rec.get("kind", "topic"),
            "title": rec.get("title") or {"zh": slug, "en": slug},
            "url": receipt["url"] if published else None,
            "planned_url": planned_url,
            "published": published,
            "pending_publish": not published,
            "pin_nav": pin_nav,
            "nav_mounted": bool(published and pin_nav),
            "placement": rec.get("placement", "nav"),
            "degraded": bool(rec.get("degraded", False)),
            "version_id": rec.get("version_id"),
            "spec_hash": rec.get("spec_hash"),
        })
    return out


def _resolve_topic_key(rec: dict, pack: GuidancePack) -> str | None:
    return rec.get("topic_key") or next(
        (c.topic_key for c in pack.topic_tracker.clusters if c.default_slug == rec.get("slug")), None
    )


def _topic_tracker(service: Any, pack: GuidancePack) -> TopicTracker:
    # Restore works directly with the store. TopicTracker selects the sidecar or StoragePort backend.
    return TopicTracker(pack.topic_tracker, getattr(service, "store", service),
                        cooldown_turns=pack.meta.default_cooldown_turns)


def handle_turn(service: Any, owner: str, text: str, request_id: str | None = None, **kwargs: Any) -> dict[str, Any]:
    """The turn as a host gets it: first what the first message needs, the rest under `second_part.job_id`."""
    return service.hold_second_part(owner, _turn_with_cue(service, owner, text, request_id, **kwargs))


def _turn_with_cue(service: Any, owner: str, text: str, request_id: str | None = None, **kwargs: Any) -> dict[str, Any]:
    """Only add a page cue to an eligible user turn. Native guidance remains owned by the service."""
    result = service.turn(owner, text, request_id, **kwargs)
    if not kwargs.get("from_user", True) or kwargs.get("scenario") == "system" or not isinstance(result, dict):
        return result
    if getattr(service, "repository", None) is not None and not service.current_trip(owner):
        return result

    from tripwright.service import message_language

    event_id = (result.get("receipt") or {}).get("event_id")
    if request_id and event_id:
        # A retry receives a fresh context for the original event, even after later writes.
        contexts = service.store.where("contexts", owner, "source_event", [event_id])
        if contexts and contexts[0]["id"] != result.get("ctx_id"):
            return result
    turn_no = max(1, len(service.store.all("events", owner)))
    trip_id, snapshot = _trip_snapshot_from_service(service, owner)
    fare_count = len(PriceLedger.from_trip_snapshot(snapshot).fares)
    records = _load_canvases(service.store, owner)
    subpages = _subpage_entries(service.store, owner, records, trip_id=trip_id)
    pack = load_pack(allow_missing=True)
    cue = _topic_tracker(service, pack).observe(
        owner, trip_id, text, turn_no, fare_count=fare_count,
        existing_pages={e["slug"]: e["url"] or e["planned_url"] for e in subpages},
        allow_auto_budget=kwargs.get("scenario", "plan") != "quick",
    )
    if cue is None:
        return result
    lang = message_language(text)
    signals = dict(cue.as_signals(), topic_label=cue.title_en if lang == "en" else cue.title_zh,
                   owner=owner, trip_id=trip_id)
    dispatch = GuidanceRouter(pack).evaluate("turn.page_cue", "trip_local", signals, lang, turn_no,
                                             history_state={}, skip_native_owned=True)
    instruction = dispatch.slots.get("turn.page_cue.text")
    if not instruction:
        return result
    return dict(result, page_cue=dict(
        action=cue.action, topic_key=cue.topic_key, slug=cue.slug, kind=cue.kind, hits=cue.hits,
        fare_n=cue.fare_n, text=instruction,
        role_ref=dispatch.role_refs[0] if dispatch.role_refs else "tripwright-main/pages.md",
    ))


def handle_propose(service: Any, owner: str, *, canvases: list[dict[str, Any]] | None = None, **kwargs: Any) -> dict[str, Any]:
    """Handle propose(..., canvases=[...]) and restore_version canvas rollback linkage."""
    restore_version = kwargs.get("restore_version")
    if canvases is None:
        result = service.propose(owner, **kwargs)
        if restore_version is not None and isinstance(restore_version, int):
            new_ver = None
            if isinstance(result, dict):
                v = result.get("version") or result.get("number")
                if isinstance(v, int):
                    new_ver = v
            if new_ver is None:
                cur = service.versions.current(owner)
                if isinstance(cur, dict) and isinstance(cur.get("number"), int):
                    new_ver = cur["number"]
            _mark_superseded_after_version(service.store, owner, restore_version, new_version=new_ver,
                                           current_trip=service.current_trip(owner))
        return result

    if not isinstance(canvases, list):
        raise ValueError("canvases must be a list of PageDoc objects")

    trip_id, snapshot = _trip_snapshot_from_service(service, owner)
    ledger = PriceLedger.from_trip_snapshot(snapshot)
    ctx_id = str(kwargs.get("ctx_id") or "")

    compiled_ops: list[tuple[PageDoc, CompiledPage | None]] = []
    all_refusals: list[dict[str, Any]] = []

    for idx, raw in enumerate(canvases):
        if not isinstance(raw, dict):
            raise ValueError(f"canvases.{idx} must be an object")
        doc = PageDoc.model_validate(raw)
        if doc.delete:
            compiled_ops.append((doc, None))
            continue

        fail_key = (owner, ctx_id, doc.slug)
        with _FAILURE_LOCK:
            prev_failures = _CONSECUTIVE_FAILURES.get(fail_key, 0)

        try:
            compiled = compile_pagedoc(
                doc,
                ledger,
                trip_snapshot=snapshot,
                consecutive_failures=prev_failures,
                trip_id=trip_id,
            )
            compiled_ops.append((doc, compiled))
            with _FAILURE_LOCK:
                _CONSECUTIVE_FAILURES.pop(fail_key, None)
        except CanvasGuardError as err:
            if not err.privacy_findings:
                with _FAILURE_LOCK:
                    _CONSECUTIVE_FAILURES[fail_key] = prev_failures + 1
            for ref in err.refusals:
                entry = ref.to_dict()
                entry["canvas_slug"] = doc.slug
                all_refusals.append(entry)

    if all_refusals:
        return {
            "status": "rejected",
            "ctx_id": ctx_id,
            "draft_id": None,
            "refusals": all_refusals,
            "checks": {"conflicts": [], "unverified": []},
            "notice": (
                "Canvas proposal refused by SpecLedgerGuard; fix the listed field_path items "
                "using suggested_fare_ids, assumption=True with amount_minor, or a declared assumption_key and retry."
            ),
        }

    result = service.propose(owner, **kwargs)
    if not isinstance(result, dict):
        return result
    draft_id = result.get("draft_id")
    if not draft_id or result.get("status") in ("rejected", "refused", "error"):
        return result
    base_ver = kwargs.get("base_version")
    if base_ver is None:
        base_ver = service.versions.current(owner).get("number", 0)

    receipts: list[dict[str, Any]] = []
    for doc, compiled in compiled_ops:
        # Stage drafts under an isolated draft ID so uncommitted proposals NEVER overwrite live active pages.
        draft_rec_id = f"cvdraft:{trip_id}:{draft_id}:{doc.slug}"
        if doc.delete:
            record = {
                "id": draft_rec_id,
                "record_kind": "draft",
                "trip_id": trip_id,
                "slug": doc.slug,
                "kind": doc.kind,
                "title": {"zh": doc.slug, "en": doc.slug},
                "status": "staged_delete",
                "draft_id": draft_id,
                "base_version": base_ver,
                "version_id": None,
                "pin_nav": False,
                "placement": doc.placement,
                "public_share": doc.public_share,
                "degraded": False,
                "spec_hash": None,
                "spec": None,
                "updated_at": storage.now(),
            }
        else:
            assert compiled is not None
            record = {
                "id": draft_rec_id,
                "record_kind": "draft",
                "trip_id": trip_id,
                "slug": compiled.slug,
                "kind": compiled.kind,
                "title": compiled.title,
                "status": "staged",
                "draft_id": draft_id,
                "base_version": base_ver,
                "version_id": None,
                "pin_nav": compiled.pin_nav,
                "placement": compiled.placement,
                "day": compiled.day,
                "public_share": compiled.public_share,
                "degraded": compiled.degraded,
                "contains_assumption": compiled.contains_assumption,
                "stale_evidence_ids": compiled.stale_evidence_ids,
                "spec_hash": compiled.spec_hash,
                "spec": compiled.render_ir,
                "mcp_app": compiled.mcp_app_payload,
                "miniapp": compiled.miniapp_payload,
                "fallback_markdown": compiled.fallback_markdown,
                "updated_at": storage.now(),
            }
        record["topic_key"] = doc.topic_key
        _save_canvas(service.store, owner, record)
        receipts.append({
            "slug": record["slug"],
            "kind": record["kind"],
            "title": record["title"],
            "status": record["status"],
            "degraded": record["degraded"],
            "pin_nav": record["pin_nav"],
            "spec_hash": record["spec_hash"],
        })

    return dict(result, canvases=receipts)


def _sync_page_topics(store: Any, owner: str, before: list[dict], changed: list[dict], pack: GuidancePack) -> None:
    """Refresh only affected topics. Another slug may still be active for the same topic."""
    live = {r["id"]: r for r in _live_records(before)}
    affected = set()
    for rec in changed:
        previous = live.get(rec["id"])
        for page in (previous, rec):
            if page and (key := _resolve_topic_key(page, pack)):
                affected.add((page.get("trip_id") or "trip", key))
        live[rec["id"]] = rec
    if affected:
        tracker = _topic_tracker(store, pack)
        active = {(r.get("trip_id") or "trip", _resolve_topic_key(r, pack))
                  for r in live.values() if r.get("status") == "active"}
        for trip_id, key in affected:
            mark = tracker.mark_page_created if (trip_id, key) in active else tracker.mark_page_removed
            mark(owner, trip_id, key)


def _mark_superseded_after_version(
    store: Any,
    owner: str,
    restore_version: int,
    *,
    new_version: int | None = None,
    current_trip: str | None = None,
) -> list[str]:
    """Restore each live canvas slug to its exact state at or before restore_version,
    and snapshot that restored state at new_version so future restores back to new_version stay exact."""
    records = _load_canvases(store, owner)
    best_hist: dict[tuple[str, str], dict[str, Any]] = {}
    all_keys: set[tuple[str, str]] = set()
    live_by_key: dict[tuple[str, str], dict[str, Any]] = {}

    for rec in records:
        rkind = _record_kind(rec)
        if rkind not in ("live", "history"):
            continue
        key = (str(rec.get("trip_id") or "trip"), str(rec.get("slug") or ""))
        if not key[1] or (current_trip and key[0] != current_trip):
            continue
        if rkind == "live":
            live_by_key[key] = rec
            all_keys.add(key)
        elif rkind == "history":
            all_keys.add(key)
            ver = rec.get("version_id")
            if isinstance(ver, int) and ver <= restore_version:
                prev = best_hist.get(key)
                if prev is None or int(prev.get("version_id") or 0) <= ver:
                    best_hist[key] = rec

    touched: list[dict] = []
    now_iso = storage.now()
    for key in sorted(all_keys):
        trip_id, slug = key
        snap = best_hist.get(key)
        live = live_by_key.get(key)
        live_id = f"cv:{trip_id}:{slug}"
        if snap is not None:
            restored = dict(snap)
            restored["id"] = live_id
            restored["record_kind"] = "live"
            restored["restored_from_version"] = snap.get("version_id")
            restored["updated_at"] = now_iso
            restored.pop("superseded_at_restore", None)
            _save_canvas(store, owner, restored)
            if isinstance(new_version, int):
                hist_rec = dict(
                    restored,
                    id=f"cvhist:{trip_id}:{new_version}:{slug}",
                    record_kind="history",
                    version_id=new_version,
                )
                _save_canvas(store, owner, hist_rec)
            touched.append(restored)
        elif live is not None:
            ver = live.get("version_id")
            if live.get("status") == "active" and isinstance(ver, int) and ver > restore_version:
                updated = dict(
                    live,
                    id=live_id,
                    record_kind="live",
                    status="superseded_by_undo",
                    superseded_at_restore=restore_version,
                    updated_at=now_iso,
                )
                _save_canvas(store, owner, updated)
                if isinstance(new_version, int):
                    hist_rec = dict(
                        updated,
                        id=f"cvhist:{trip_id}:{new_version}:{slug}",
                        record_kind="history",
                        version_id=new_version,
                    )
                    _save_canvas(store, owner, hist_rec)
                touched.append(updated)
            elif isinstance(new_version, int) and live.get("status") in ("deleted", "superseded_by_undo"):
                hist_rec = dict(
                    live,
                    id=f"cvhist:{trip_id}:{new_version}:{slug}",
                    record_kind="history",
                    version_id=new_version,
                )
                _save_canvas(store, owner, hist_rec)
    if touched:
        _sync_page_topics(store, owner, records, touched, load_pack(allow_missing=True))
    return [rec["slug"] for rec in touched]


def _publication_guidance(service: Any, owner: str, draft_id: str, result: dict, activated: list[dict],
                          pack: GuidancePack) -> dict:
    page = result.get("page") or {}
    slugs = {rec["slug"] for rec in activated}
    published = [entry for entry in page.get("subpages") or []
                 if entry["slug"] in slugs and entry.get("published") is True
                 and isinstance(entry.get("url"), str) and entry["url"].startswith(("https://", "http://"))]
    if not published:
        return result
    lang = getattr(service, "language", "zh")
    try:
        draft = service.store.get("drafts", owner, draft_id)
        context = service.store.get("contexts", owner, draft["ctx_id"])
        lang = context.get("language") or context.get("lang") or lang
    except (ValueError, KeyError):
        pass  # Older drafts may no longer have a context.
    entry = published[0]
    title = entry["title"]
    signals = dict(owner=owner, trip_id=activated[0]["trip_id"], subpages_changed=len(published),
                   title_zh=title.get("zh"), title_en=title.get("en"), subpage_url=entry["url"],
                   main_url=page.get("public_url") or "")
    turn_no = max(1, len(service.store.all("events", owner)))
    dispatch = GuidanceRouter(pack).evaluate("commit.after_publish", "turn_only", signals, lang, turn_no,
                                             history_state={}, skip_native_owned=True)
    say = dispatch.slots.get("commit.tell_user.page_say")
    if not say:
        return result
    if entry["url"] not in say:
        # Never pass along a truncated link when a long title or URL exceeds the card budget.
        say = entry["url"]
    return dict(result, tell_user=dict(result.get("tell_user") or {}, page_say=say))


def handle_commit(
    service: Any,
    owner: str,
    draft_id: str,
    idempotency_key: str | None = None,
    *,
    accept_unverified: bool = False,
    ask_first: bool = False,
) -> dict[str, Any]:
    """Commit draft and promote staged canvases to live + immutable version history."""
    result = service.commit(owner, draft_id, idempotency_key, accept_unverified=accept_unverified, ask_first=ask_first)
    version_num = (
        result.get("number")
        if isinstance(result, dict) and isinstance(result.get("number"), int)
        else (result.get("version") if isinstance(result, dict) and isinstance(result.get("version"), int) else service.versions.current(owner).get("number"))
    )
    records = _load_canvases(service.store, owner)
    existing_live = {r["id"]: r for r in _live_records(records)}
    activated: list[dict] = []
    deleted: list[dict] = []
    now_iso = storage.now()
    for rec in records:
        if _record_kind(rec) == "draft" and rec.get("draft_id") == draft_id and rec.get("status") in ("staged", "staged_delete"):
            new_status = "deleted" if rec["status"] == "staged_delete" else "active"
            trip_id = str(rec.get("trip_id") or "trip")
            slug = str(rec["slug"])
            live_id = f"cv:{trip_id}:{slug}"
            live_rec = dict(
                rec,
                id=live_id,
                record_kind="live",
                status=new_status,
                version_id=version_num,
                updated_at=now_iso,
            )
            if new_status == "active" and rec.get("topic_key") is None:
                prev_live = existing_live.get(live_id)
                if prev_live is not None and prev_live.get("status") == "active" and prev_live.get("topic_key"):
                    live_rec["topic_key"] = prev_live["topic_key"]
            hist_rec = dict(
                live_rec,
                id=f"cvhist:{trip_id}:{version_num}:{slug}",
                record_kind="history",
            )
            done_draft = dict(rec, status="committed", version_id=version_num, updated_at=now_iso)
            _save_canvas(service.store, owner, live_rec)
            _save_canvas(service.store, owner, hist_rec)
            _save_canvas(service.store, owner, done_draft)
            (activated if new_status == "active" else deleted).append(live_rec)

    refreshed = _load_canvases(service.store, owner)
    if activated or deleted or any(r.get("status") == "active" for r in _live_records(refreshed)):
        current = service.versions.current(owner)
        trip_id = service.current_trip(owner) or (current.get("plan") or {}).get("id")
        base_url = (result.get("page") or {}).get("public_url") if isinstance(result, dict) else None
        subpages = _subpage_entries(service.store, owner, refreshed, trip_id=trip_id, base_url=base_url)
        if isinstance(result, dict) and subpages:
            page = dict(result.get("page") or {})
            page["subpages"] = subpages
            result = dict(result, page=page)
    if activated or deleted:
        pack = load_pack(allow_missing=True)
        _sync_page_topics(service.store, owner, records, activated + deleted, pack)
        if activated and isinstance(result, dict):
            result = _publication_guidance(service, owner, draft_id, result, activated, pack)
    return result


def handle_state(
    service: Any,
    owner: str,
    view: str,
    date: str | None = None,
    draft_id: str | None = None,
    role: str | None = None,
) -> dict[str, Any]:
    """Read-only state(view='canvases') and page.subpages enrichment on state(view='sync')."""
    if view == "canvases":
        service.bound(owner)
        current = service.versions.current(owner)
        trip_id = service.current_trip(owner) or (current.get("plan") or {}).get("id")
        records = _load_canvases(service.store, owner)
        selected: list[dict[str, Any]] = []
        for rec in records:
            if trip_id and rec.get("trip_id") not in (None, trip_id):
                continue
            rkind = _record_kind(rec)
            if rkind == "live" and rec.get("status") != "deleted":
                selected.append(rec)
            elif draft_id is not None and rkind == "draft" and rec.get("draft_id") == draft_id and rec.get("status") in ("staged", "staged_delete"):
                selected.append(rec)
        visible = [
            {
                "slug": rec["slug"],
                "kind": rec.get("kind", "topic"),
                "title": rec.get("title"),
                "status": rec.get("status"),
                "pin_nav": bool(rec.get("pin_nav", True)),
                "placement": rec.get("placement", "nav"),
                "day": rec.get("day"),
                "degraded": bool(rec.get("degraded", False)),
                "stale_evidence_count": len(rec.get("stale_evidence_ids") or []),
                "version_id": rec.get("version_id"),
                "spec_hash": rec.get("spec_hash"),
            }
            for rec in selected
        ]
        subpages = _subpage_entries(service.store, owner, records, trip_id=trip_id)
        return {"trip_id": trip_id, "canvases": visible, "subpages": subpages, "now": service.clock(owner)}

    if view == "role" and role:
        try:
            return service.state(owner, view, date, draft_id, role)
        except Exception:
            doc = GuidanceRouter(load_pack()).get_role_doc(role)
            return {
                "role": role,
                "name": doc.get("name", role),
                "text": doc["text"],
                "source": doc.get("source", "guidance_role_docs"),
            }

    result = service.state(owner, view, date, draft_id, role)
    if view == "sync" and isinstance(result, dict):
        records = _load_canvases(service.store, owner)
        if any(r.get("status") == "active" for r in _live_records(records)):
            current = service.versions.current(owner)
            trip_id = service.current_trip(owner) or (current.get("plan") or {}).get("id")
            base_url = (result.get("page") or {}).get("public_url")
            subpages = _subpage_entries(service.store, owner, records, trip_id=trip_id, base_url=base_url)
            if subpages:
                page = dict(result.get("page") or {})
                page["subpages"] = subpages
                result = dict(result, page=page)
    return result
