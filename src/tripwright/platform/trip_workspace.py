"""Multi-tenant cloud workspace bridging official cloud web/API/MCP directly onto the core 7-tool Tripwright engine.

Zero edits to core hot zones (query.py, service.py, storage.py, adapters/mcp.py):
- Each (user_id, trip_id) pair runs inside an isolated Tripwright(store, repository=None) tenant key
  `{user_id}:{trip_id}` backed by the shared StoragePort (SQLite/PostgreSQL).
- Ownership is enforced at a single choke point (`_require_trip`) backed by persistent `cloud_user_trips`.
- Cloud `/mcp` mounts the real 7-tool `tripwright.adapters.mcp.create_server` with `request_user` ContextVar
  bound to the authenticated caller's owned tenant key, unifying self-hosted and official cloud backends.
"""
from __future__ import annotations

import copy
import html
import json
import re
import secrets
import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp

from tripwright.adapters.mcp import create_server, request_user
from tripwright.genui.bridge import handle_commit, handle_propose, handle_state, handle_turn
from tripwright.genui.compiler import CompiledPage, compile_pagedoc
from tripwright.genui.evidence_graph import build_evidence_graph
from tripwright.genui.guard import GuardResult, PriceLedger, find_bare_price_literal
from tripwright.platform.oauth_login import OAuthLoginService, private_headers
from tripwright.ports.storage import StoragePort
from tripwright.service import Tripwright
from tripwright.site.islands import render_canvas_pages
from tripwright.site.privacy import PUBLIC_BLOCKS, Policy, scan_text

_TRIP_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,47}$")
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
# Someone may connect an AI app before making a trip on the website. Their work goes here and is listed once saved.
_FIRST_TRIP_ID = "first-trip"
_NO_TRIP_YET = (
    "There is no saved trip yet, so there is nothing to read. Ask the user where and when they want to go, then save it: "
    "turn with their words, propose with base_version=0 and a plan shaped like state(view='blank'), then commit. "
    "It then also shows on the website."
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _safe_slug(text: str, fallback: str = "trip") -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    cleaned = re.sub(r"-{2,}", "-", cleaned)[:28].strip("-")
    suffix = secrets.token_hex(3)
    return f"{cleaned or fallback}-{suffix}"


def _clean_text_for_canvas(value: str) -> str:
    """Keep user-visible notes free of bare unverified currency literals so SpecLedgerGuard stays clean."""
    text = " ".join((value or "").split()).strip()
    for _ in range(10):
        bare = find_bare_price_literal(text)
        if not bare:
            break
        text = text.replace(bare, "[待核金额]")
    return text


class WorkspaceError(ValueError):
    def __init__(self, message: str, *, code: str, status_code: int) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code


@dataclass(frozen=True)
class TripRecord:
    user_id: str
    trip_id: str
    title: str
    created_at: str
    updated_at: str
    is_active: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "trip_id": self.trip_id,
            "owner_user_id": self.user_id,
            "title": self.title,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "is_active": self.is_active,
        }


class CloudTripIndex:
    """Persistent SQLite index mapping authenticated user_ids to their private trip_ids."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self._lock = threading.RLock()
        self._path = str(db_path)
        self._conn = sqlite3.connect(self._path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        if self._path != ":memory:":
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS cloud_user_trips (
                user_id TEXT NOT NULL,
                trip_id TEXT NOT NULL,
                title TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                is_active INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (user_id, trip_id)
            );
            CREATE INDEX IF NOT EXISTS idx_cloud_user_trips_user ON cloud_user_trips(user_id, updated_at DESC);
            CREATE TABLE IF NOT EXISTS revoked_sessions (
                jti TEXT PRIMARY KEY,
                expires_at REAL NOT NULL
            );
            """
        )

    def revoke_session(self, jti: str, expires_at: float) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO revoked_sessions (jti, expires_at) VALUES (?, ?)",
                (jti, float(expires_at)),
            )
            self._conn.execute("DELETE FROM revoked_sessions WHERE expires_at <= ?", (time.time(),))

    def is_session_revoked(self, jti: str, now_ts: float) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT expires_at FROM revoked_sessions WHERE jti = ?",
                (jti,),
            ).fetchone()
            return bool(row and float(row["expires_at"]) > now_ts)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def register(self, user_id: str, trip_id: str, title: str, *, set_active: bool = True) -> TripRecord:
        now = _utc_now()
        with self._lock:
            if set_active:
                self._conn.execute("UPDATE cloud_user_trips SET is_active = 0 WHERE user_id = ?", (user_id,))
            self._conn.execute(
                """
                INSERT INTO cloud_user_trips (user_id, trip_id, title, created_at, updated_at, is_active)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id, trip_id) DO UPDATE SET
                    title = excluded.title,
                    updated_at = excluded.updated_at,
                    is_active = CASE WHEN excluded.is_active = 1 THEN 1 ELSE cloud_user_trips.is_active END
                """,
                (user_id, trip_id, title, now, now, 1 if set_active else 0),
            )
            return self.get(user_id, trip_id)  # type: ignore[return-value]

    def touch(self, user_id: str, trip_id: str, *, title: str | None = None) -> None:
        now = _utc_now()
        with self._lock:
            if title is not None:
                self._conn.execute(
                    "UPDATE cloud_user_trips SET title = ?, updated_at = ? WHERE user_id = ? AND trip_id = ?",
                    (title, now, user_id, trip_id),
                )
            else:
                self._conn.execute(
                    "UPDATE cloud_user_trips SET updated_at = ? WHERE user_id = ? AND trip_id = ?",
                    (now, user_id, trip_id),
                )

    def set_active(self, user_id: str, trip_id: str) -> None:
        with self._lock:
            self._conn.execute("UPDATE cloud_user_trips SET is_active = 0 WHERE user_id = ?", (user_id,))
            self._conn.execute(
                "UPDATE cloud_user_trips SET is_active = 1, updated_at = ? WHERE user_id = ? AND trip_id = ?",
                (_utc_now(), user_id, trip_id),
            )

    def get(self, user_id: str, trip_id: str) -> TripRecord | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT user_id, trip_id, title, created_at, updated_at, is_active "
                "FROM cloud_user_trips WHERE user_id = ? AND trip_id = ?",
                (user_id, trip_id),
            ).fetchone()
            return self._row(row) if row else None

    def active_for(self, user_id: str) -> TripRecord | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT user_id, trip_id, title, created_at, updated_at, is_active "
                "FROM cloud_user_trips WHERE user_id = ? ORDER BY is_active DESC, updated_at DESC LIMIT 1",
                (user_id,),
            ).fetchone()
            return self._row(row) if row else None

    def list_for(self, user_id: str) -> list[TripRecord]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT user_id, trip_id, title, created_at, updated_at, is_active "
                "FROM cloud_user_trips WHERE user_id = ? ORDER BY is_active DESC, updated_at DESC",
                (user_id,),
            ).fetchall()
            return [self._row(r) for r in rows]

    @staticmethod
    def _row(row: sqlite3.Row) -> TripRecord:
        return TripRecord(
            user_id=row["user_id"],
            trip_id=row["trip_id"],
            title=row["title"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            is_active=bool(row["is_active"]),
        )


def _date_range(start_str: str, end_str: str) -> list[str]:
    try:
        s = date.fromisoformat(start_str)
        e = date.fromisoformat(end_str)
    except ValueError:
        raise WorkspaceError("start and end must be YYYY-MM-DD", code="invalid_dates", status_code=400) from None
    if e < s:
        raise WorkspaceError("end date cannot be earlier than start date", code="invalid_dates", status_code=400)
    if (e - s).days > 30:
        raise WorkspaceError("trip span cannot exceed 31 days in local workspace mode", code="invalid_dates", status_code=400)
    return [(s + timedelta(days=i)).isoformat() for i in range((e - s).days + 1)]


def _build_initial_plan(
    *,
    trip_id: str,
    title: str,
    start: str,
    end: str,
    areas: list[str],
    traveler_name: str,
    initial_note: str,
) -> dict[str, Any]:
    dates = _date_range(start, end)
    clean_areas = [a.strip() for a in areas if isinstance(a, str) and a.strip()] or ["市中心"]
    primary_area = clean_areas[0]
    days: list[dict[str, Any]] = []
    for idx, d in enumerate(dates, 1):
        block_text = (
            initial_note.strip()
            if idx == 1 and initial_note.strip()
            else f"第 {idx} 天：探索 {primary_area} 并安排核心活动"
        )
        days.append(
            {
                "date": d,
                "title": f"第 {idx} 天 · {primary_area}",
                "area": primary_area,
                "notes": None,
                "plans": [
                    {
                        "id": f"P{idx}",
                        "name": "主方案",
                        "note": None,
                        "tracks": [
                            {
                                "subject": ["p1"],
                                "blocks": [
                                    {
                                        "id": f"d{idx}b1",
                                        "start": "09:30",
                                        "end": "12:00",
                                        "kind": "visit",
                                        "text": block_text,
                                    }
                                ],
                            }
                        ],
                    }
                ],
                "anchors": [],
            }
        )
    return {
        "id": trip_id,
        "title": title,
        "start": start,
        "end": end,
        "timezone": "Europe/Stockholm",
        "areas": clean_areas,
        "people": [{"id": "p1", "name": traveler_name.strip() or "旅伴"}],
        "default_pace": "relaxed",
        "budgets": {},
        "places": [],
        "bookings": [],
        "days": days,
    }


def _schedule_canvas_doc(trip_id: str, plan: dict[str, Any]) -> dict[str, Any]:
    rows = []
    for i, day in enumerate(plan.get("days") or []):
        blocks = []
        for p in (day.get("plans") or [])[:1]:
            for tr in p.get("tracks") or []:
                for blk in tr.get("blocks") or []:
                    st = blk.get("start") or ""
                    txt = _clean_text_for_canvas(str(blk.get("text") or ""))
                    if txt:
                        blocks.append(f"{st} {txt}".strip())
        rows.append(
            {
                "id": f"row{i}",
                "label": str(day.get("date") or f"Day {i+1}"),
                "cells": {
                    "area": _clean_text_for_canvas(str(day.get("area") or "—")),
                    "theme": _clean_text_for_canvas(str(day.get("title") or "当日安排")),
                    "detail": " → ".join(blocks) or "待安排",
                },
            }
        )
    return {
        "slug": f"{trip_id}-schedule"[:40],
        "kind": "topic",
        "title": "每日行程",
        "summary": "与云端 Tripwright 核心版本实时同步的逐日行程表。",
        "pin_nav": True,
        "blocks": [
            {
                "type": "comparison_table",
                "title": _clean_text_for_canvas(str(plan.get("title") or "逐日安排")),
                "columns": [
                    {"key": "area", "label": "区域"},
                    {"key": "theme", "label": "主题"},
                    {"key": "detail", "label": "行程要点"},
                ],
                "rows": rows,
            }
        ],
    }


def _extract_edit_plan(
    plan: dict[str, Any],
    *,
    instruction: str,
    day_date: str | None = None,
    new_title: str | None = None,
    add_block_text: str | None = None,
    block_start: str | None = None,
    add_requirement: str | None = None,
    topic_title: str | None = None,
    topic_body: str | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """Deterministically apply a user's AI-edit instruction onto a target day, ledger item, and canvas list."""
    days = plan.get("days") or []
    if not days:
        raise WorkspaceError("Trip has no days to edit", code="empty_plan", status_code=400)
    target_day = None
    if day_date:
        target_day = next((d for d in days if d.get("date") == day_date), None)
        if target_day is None:
            raise WorkspaceError(f"Unknown day_date: {day_date}", code="invalid_day", status_code=400)
    else:
        m_day = re.search(r"第\s*(\d+)\s*天|day\s*(\d+)", instruction, re.I)
        if m_day:
            idx = int(m_day.group(1) or m_day.group(2)) - 1
            if 0 <= idx < len(days):
                target_day = days[idx]
        if target_day is None:
            target_day = days[0]

    patched_day = copy.deepcopy(target_day)
    clean_instr = _clean_text_for_canvas(instruction)
    if new_title and new_title.strip():
        patched_day["title"] = new_title.strip()[:90]
    else:
        m_title = re.search(r"(?:改成|改为|调整为|换成)\s*([^，。；\n]{2,40})", instruction)
        if m_title:
            patched_day["title"] = m_title.group(1).strip()
        elif not add_block_text:
            patched_day["title"] = f"{patched_day.get('title') or '行程'}（已按 AI 建议调整）"

    plans_list = patched_day.get("plans") or []
    if not plans_list:
        plans_list = [{"id": "P1", "name": "主方案", "note": None, "tracks": [{"subject": ["p1"], "blocks": []}]}]
        patched_day["plans"] = plans_list
    tracks = plans_list[0].get("tracks") or [{"subject": ["p1"], "blocks": []}]
    plans_list[0]["tracks"] = tracks
    blocks = list(tracks[0].get("blocks") or [])
    new_block_text = (add_block_text or "").strip() or f"AI 调整：{clean_instr[:140]}"
    blocks.append(
        {
            "id": f"ai{secrets.token_hex(3)}",
            "start": (block_start or "14:00").strip()[:5],
            "end": "16:30",
            "kind": "visit",
            "text": new_block_text,
        }
    )
    tracks[0]["blocks"] = blocks

    # Rebuild full plan copy so schedule canvas reflects the newly edited day immediately.
    next_plan = copy.deepcopy(plan)
    next_plan["days"] = [patched_day if d.get("date") == patched_day.get("date") else d for d in days]
    canvases: list[dict[str, Any]] = [_schedule_canvas_doc(str(plan.get("id") or "trip"), next_plan)]

    if (topic_title and topic_title.strip()) or re.search(r"专题页|比对页|页面|汇总|抱石|滑雪", instruction):
        t_title = (topic_title or "").strip() or "AI 专题建议"
        t_body = _clean_text_for_canvas((topic_body or "").strip() or f"根据指令「{clean_instr}」生成的专属专题说明。")
        t_slug = f"{plan.get('id', 'trip')}-ai-topic"[:40]
        canvases.append(
            {
                "slug": t_slug,
                "kind": "topic",
                "title": t_title,
                "summary": f"随行程更新自动生成的专题页（{patched_day.get('date')}）。",
                "pin_nav": True,
                "blocks": [{"type": "markdown_note", "title": t_title, "body": t_body}],
            }
        )

    req_items: list[dict[str, Any]] = []
    req_text = (add_requirement or "").strip()
    if req_text:
        req_items.append({"text": req_text, "quote": req_text})
    return patched_day, canvases, req_items


class CloudTripWorkspace:
    """Owner-isolated cloud workspace backed directly by the core 7-tool Tripwright engine."""

    def __init__(self, store: StoragePort, index: CloudTripIndex) -> None:
        self.store = store
        self.index = index
        self.service = Tripwright(store, repository=None)
        self._lock = threading.RLock()

    @staticmethod
    def _tenant_key(user_id: str, trip_id: str) -> str:
        return f"{user_id}:{trip_id}"

    def _require_trip(self, user_id: str, trip_id: str) -> TripRecord:
        if not _TRIP_ID_RE.fullmatch(trip_id or ""):
            raise WorkspaceError("Invalid trip_id", code="invalid_trip_id", status_code=400)
        rec = self.index.get(user_id, trip_id)
        if rec is None:
            raise WorkspaceError("Trip not found", code="trip_not_found", status_code=404)
        return rec

    def _resolve_active_trip(self, user_id: str, trip_id: str | None = None) -> TripRecord | None:
        if trip_id:
            return self._require_trip(user_id, trip_id)
        return self.index.active_for(user_id)

    def list_trips(self, user_id: str) -> list[dict[str, Any]]:
        out = []
        for rec in self.index.list_for(user_id):
            owner = self._tenant_key(user_id, rec.trip_id)
            cur = self.service.versions.current(owner)
            plan = cur.get("plan") or {}
            out.append(
                {
                    **rec.to_dict(),
                    "title": plan.get("title") or rec.title,
                    "start": plan.get("start"),
                    "end": plan.get("end"),
                    "areas": plan.get("areas") or [],
                    "version": cur.get("number", 0),
                    "days_count": len(plan.get("days") or []),
                }
            )
        return out

    def create_trip(
        self,
        user_id: str,
        *,
        title: str,
        trip_id: str | None = None,
        start: str = "2027-02-08",
        end: str = "2027-02-10",
        areas: list[str] | None = None,
        traveler_name: str = "旅伴",
        initial_note: str = "",
    ) -> dict[str, Any]:
        clean_title = (title or "").strip()[:90]
        if not clean_title:
            raise WorkspaceError("title is required", code="invalid_title", status_code=400)
        if scan_text(clean_title + "\n" + (initial_note or ""), Policy(blocks=PUBLIC_BLOCKS)):
            raise WorkspaceError("Input blocked by privacy policy", code="privacy_blocked", status_code=422)
        if trip_id:
            tid = trip_id.strip().lower()
            if not _TRIP_ID_RE.fullmatch(tid):
                raise WorkspaceError("trip_id must match [a-z0-9._-]{1,48}", code="invalid_trip_id", status_code=400)
            if self.index.get(user_id, tid) is not None:
                raise WorkspaceError("Trip ID already exists for this user", code="trip_exists", status_code=409)
        else:
            tid = _safe_slug(clean_title, fallback="trip")

        plan = _build_initial_plan(
            trip_id=tid,
            title=clean_title,
            start=start,
            end=end,
            areas=areas or ["市中心"],
            traveler_name=traveler_name,
            initial_note=initial_note,
        )
        schedule_canvas = _schedule_canvas_doc(tid, plan)
        owner = self._tenant_key(user_id, tid)
        with self._lock:
            t = handle_turn(self.service, owner, f"新建行程：{clean_title}（{start} 至 {end}）")
            p = handle_propose(
                self.service,
                owner,
                ctx_id=t["ctx_id"],
                base_version=t.get("base_version", 0),
                plan=plan,
                canvases=[schedule_canvas],
            )
            if not p.get("draft_id") or p.get("refusals"):
                raise WorkspaceError(
                    f"Trip creation refused: {p.get('refusals')}",
                    code="proposal_refused",
                    status_code=422,
                )
            c = handle_commit(self.service, owner, p["draft_id"], accept_unverified=True)
            if c.get("refusals"):
                raise WorkspaceError(f"Trip commit refused: {c.get('refusals')}", code="commit_refused", status_code=422)
            self.index.register(user_id, tid, clean_title, set_active=True)
        return self.get_trip_detail(user_id, tid)

    def ai_edit_trip(
        self,
        user_id: str,
        trip_id: str,
        *,
        instruction: str,
        day_date: str | None = None,
        new_title: str | None = None,
        add_block_text: str | None = None,
        block_start: str | None = None,
        add_requirement: str | None = None,
        topic_title: str | None = None,
        topic_body: str | None = None,
    ) -> dict[str, Any]:
        rec = self._require_trip(user_id, trip_id)
        instr = (instruction or "").strip()
        if not instr or len(instr) > 1000:
            raise WorkspaceError("instruction must be 1..1000 chars", code="invalid_instruction", status_code=400)
        joined = "\n".join(filter(None, [instr, new_title, add_block_text, add_requirement, topic_title, topic_body]))
        if scan_text(joined, Policy(blocks=PUBLIC_BLOCKS)):
            raise WorkspaceError("Edit blocked by privacy policy", code="privacy_blocked", status_code=422)

        owner = self._tenant_key(user_id, rec.trip_id)
        with self._lock:
            before = self.service.versions.current(owner)
            plan = before.get("plan")
            if not plan:
                raise WorkspaceError("Trip has no committed plan yet", code="empty_plan", status_code=400)
            prev_ver = int(before.get("number") or 0)
            req_clean = (add_requirement or "").strip()
            turn_text = instr if not req_clean or req_clean in instr else f"{instr}\n需求：{req_clean}"
            t = handle_turn(self.service, owner, turn_text)
            event_id = (t.get("receipt") or {}).get("event_id") or ""
            patched_day, canvases, req_items = _extract_edit_plan(
                plan,
                instruction=instr,
                day_date=day_date,
                new_title=new_title,
                add_block_text=add_block_text,
                block_start=block_start,
                add_requirement=add_requirement,
                topic_title=topic_title,
                topic_body=topic_body,
            )
            changes = None
            if req_items and event_id:
                changes = {
                    "items": [
                        {
                            "kind": "preference",
                            "key": f"pref_{secrets.token_hex(3)}",
                            "text": item["text"],
                            "quote": item["quote"],
                            "subject": ["*"],
                            "strength": "prefer",
                            "source": {"event": event_id, "basis": "user_explicit"},
                        }
                        for item in req_items
                    ]
                }
            p = handle_propose(
                self.service,
                owner,
                ctx_id=t["ctx_id"],
                base_version=t.get("base_version", prev_ver),
                days=[patched_day],
                changes=changes,
                canvases=canvases,
            )
            if not p.get("draft_id") or p.get("refusals"):
                raise WorkspaceError(f"Edit refused: {p.get('refusals')}", code="proposal_refused", status_code=422)
            c = handle_commit(self.service, owner, p["draft_id"], accept_unverified=True)
            if c.get("refusals"):
                raise WorkspaceError(f"Commit refused: {c.get('refusals')}", code="commit_refused", status_code=422)
            self.index.set_active(user_id, rec.trip_id)
        detail = self.get_trip_detail(user_id, rec.trip_id)
        detail["previous_version"] = prev_ver
        detail["commit_receipt"] = {
            "version": detail["version"],
            "version_id": c.get("id") or c.get("version_id"),
            "draft_id": p["draft_id"],
        }
        return detail

    def _active_canvas_records(self, user_id: str, trip_id: str) -> list[dict[str, Any]]:
        owner = self._tenant_key(user_id, trip_id)
        rows = self.store.all("canvases", owner)
        live = []
        for rec in rows:
            if rec.get("record_kind") == "live" and rec.get("status") == "active" and isinstance(rec.get("spec"), dict):
                live.append(rec)
        return live

    def _synthesize_graph_canvas(self, user_id: str, trip_id: str) -> dict[str, Any] | None:
        owner = self._tenant_key(user_id, trip_id)
        cur = self.service.versions.current(owner)
        plan = cur.get("plan")
        if not plan:
            return None
        snapshot = {
            "trip_id": trip_id,
            "plan": plan,
            "items": self.store.all("items", owner),
            "decisions": self.store.all("decisions", owner),
            "evidence": self.store.all("evidence", owner),
            "pending_checks": self.store.all("pending_checks", owner),
        }
        graph = build_evidence_graph(snapshot)
        slug = f"{trip_id}-evidence"[:40]
        doc = {
            "slug": slug,
            "kind": "graph",
            "title": "需求与证据",
            "summary": "来自核心账本与计划版本的实时图谱视图。",
            "pin_nav": True,
            "blocks": [{"type": "evidence_graph", "title": "核验与需求图谱", "graph": graph}],
        }
        compiled = compile_pagedoc(doc, PriceLedger.from_trip_snapshot(snapshot), trip_snapshot=snapshot, trip_id=trip_id)
        return {
            "slug": compiled.slug,
            "kind": compiled.kind,
            "title": compiled.title,
            "pin_nav": compiled.pin_nav,
            "contains_assumption": compiled.contains_assumption,
            "spec_hash": compiled.spec_hash,
            "spec": compiled.render_ir,
            "version_id": cur.get("number", 0),
        }

    def _canvas_records_with_live_schedule(self, user_id: str, trip_id: str) -> list[dict[str, Any]]:
        owner = self._tenant_key(user_id, trip_id)
        cur = self.service.versions.current(owner)
        plan = cur.get("plan")
        live = list(self._active_canvas_records(user_id, trip_id))
        by_slug = {r["slug"]: r for r in live}
        # Always keep schedule canvas fresh with the latest committed plan (including MCP-only day edits).
        if plan:
            sched_doc = _schedule_canvas_doc(trip_id, plan)
            sched_slug = sched_doc["slug"]
            existing = by_slug.get(sched_slug)
            if existing is None or int(existing.get("version_id") or 0) < int(cur.get("number") or 0):
                snapshot = {"trip_id": trip_id, "plan": plan, "items": [], "evidence": [], "pending_checks": []}
                compiled = compile_pagedoc(sched_doc, PriceLedger.from_trip_snapshot(snapshot), trip_snapshot=snapshot, trip_id=trip_id)
                by_slug[sched_slug] = {
                    "slug": compiled.slug,
                    "kind": compiled.kind,
                    "title": compiled.title,
                    "pin_nav": compiled.pin_nav,
                    "contains_assumption": compiled.contains_assumption,
                    "spec_hash": compiled.spec_hash,
                    "spec": compiled.render_ir,
                    "version_id": cur.get("number", 0),
                }
            graph_rec = self._synthesize_graph_canvas(user_id, trip_id)
            if graph_rec and graph_rec["slug"] not in by_slug:
                by_slug[graph_rec["slug"]] = graph_rec
        return list(by_slug.values())

    def get_trip_detail(self, user_id: str, trip_id: str) -> dict[str, Any]:
        rec = self._require_trip(user_id, trip_id)
        owner = self._tenant_key(user_id, rec.trip_id)
        cur = self.service.versions.current(owner)
        plan = cur.get("plan") or {}
        items = [i for i in self.store.all("items", owner) if i.get("status") == "active"]
        canvases = self._canvas_records_with_live_schedule(user_id, rec.trip_id)
        return {
            "trip_id": rec.trip_id,
            "owner_user_id": user_id,
            "title": plan.get("title") or rec.title,
            "version": int(cur.get("number") or 0),
            "version_id": cur.get("id"),
            "plan": plan,
            "items": items,
            "canvases": [
                {
                    "slug": c["slug"],
                    "kind": c.get("kind", "topic"),
                    "title": c.get("title"),
                    "hosted_path": f"/t/{c['slug']}?trip={rec.trip_id}",
                    "version_id": c.get("version_id"),
                }
                for c in canvases
            ],
            "updated_at": rec.updated_at,
        }

    def list_canvases_api(self, user_id: str, trip_id: str | None = None) -> dict[str, Any]:
        rec = self._resolve_active_trip(user_id, trip_id)
        if rec is None:
            return {"canvases": [], "trip_meta": None}
        owner = self._tenant_key(user_id, rec.trip_id)
        cur = self.service.versions.current(owner)
        plan = cur.get("plan") or {}
        canvases = self._canvas_records_with_live_schedule(user_id, rec.trip_id)
        title = str(plan.get("title") or rec.title)
        start = str(plan.get("start") or "")
        end = str(plan.get("end") or "")
        return {
            "canvases": [
                {
                    "slug": c["slug"],
                    "title": c.get("title") or {"zh": c["slug"], "en": c["slug"]},
                    "kind": c.get("kind", "topic"),
                    "summary": (c.get("spec") or {}).get("summary"),
                    "pin_nav": bool(c.get("pin_nav", True)),
                    "hosted_path": f"/t/{c['slug']}?trip={rec.trip_id}",
                    "contains_assumption": bool(c.get("contains_assumption", False)),
                }
                for c in canvases
            ],
            "trip_meta": {
                "trip_id": rec.trip_id,
                "title": {"zh": title, "en": title},
                "start": start,
                "end": end,
                "dates": f"{start} – {end}" if start and end else "",
                "version": int(cur.get("number") or 0),
                "version_label": f"V{int(cur.get('number') or 0)}",
            },
        }

    def _find_user_canvas(self, user_id: str, slug: str, trip_id: str | None = None) -> tuple[TripRecord, dict[str, Any]] | None:
        if not _SLUG_RE.fullmatch(slug or ""):
            return None
        candidates = [self._require_trip(user_id, trip_id)] if trip_id else self.index.list_for(user_id)
        for rec in candidates:
            for cv in self._canvas_records_with_live_schedule(user_id, rec.trip_id):
                if cv["slug"] == slug:
                    return rec, cv
        return None

    def get_canvas_api(self, user_id: str, slug: str, trip_id: str | None = None) -> dict[str, Any] | None:
        found = self._find_user_canvas(user_id, slug, trip_id=trip_id)
        if found is None:
            return None
        rec, cv = found
        ir = cv["spec"]
        blocks = [ir["elements"][key] for key in ir["elements"]["root"]["children"]]
        return {
            "slug": cv["slug"],
            "trip_id": rec.trip_id,
            "title": cv.get("title") or {"zh": cv["slug"], "en": cv["slug"]},
            "kind": cv.get("kind", "topic"),
            "summary": ir.get("summary"),
            "pin_nav": bool(cv.get("pin_nav", True)),
            "hosted_path": f"/t/{cv['slug']}?trip={rec.trip_id}",
            "contains_assumption": bool(cv.get("contains_assumption", False)),
            "render_ir": dict(ir, **ir["state"], blocks=blocks),
        }

    def render_canvas_html(self, user_id: str, slug: str, trip_id: str | None = None) -> str | None:
        found = self._find_user_canvas(user_id, slug, trip_id=trip_id)
        if found is None:
            return None
        rec, cv = found
        owner = self._tenant_key(user_id, rec.trip_id)
        plan = (self.service.versions.current(owner).get("plan") or {})
        title = str(plan.get("title") or rec.title)
        all_cvs = self._canvas_records_with_live_schedule(user_id, rec.trip_id)
        pages = [
            CompiledPage(
                slug=c["slug"],
                kind=c.get("kind", "topic"),
                title=c.get("title") or {"zh": c["slug"], "en": c["slug"]},
                pin_nav=bool(c.get("pin_nav", True)),
                placement="nav",
                day=None,
                public_share=True,
                degraded=False,
                contains_assumption=bool(c.get("contains_assumption", False)),
                stale_evidence_ids=[],
                spec_hash=str(c.get("spec_hash") or "v1"),
                render_ir=c["spec"],
                mcp_app_payload={},
                miniapp_payload={},
                fallback_markdown="",
                guard=GuardResult(ok=True),
            )
            for c in all_cvs
        ]
        rendered = render_canvas_pages(
            pages,
            trip_meta={
                "title": {"zh": title, "en": title},
                "start": plan.get("start", ""),
                "end": plan.get("end", ""),
            },
        )
        body = rendered[cv["slug"] + ".html"].replace('href="index.html"', f'href="/trips/{rec.trip_id}"')
        for other in all_cvs:
            body = body.replace(f'href="{other["slug"]}.html"', f'href="/t/{other["slug"]}?trip={rec.trip_id}"')
        return body

    def trip_summary_for(self, user_id: str, trip_id: str) -> dict[str, Any] | None:
        rec = self.index.get(user_id, trip_id)
        if rec is None:
            return None
        owner = self._tenant_key(user_id, rec.trip_id)
        cur = self.service.versions.current(owner)
        plan = cur.get("plan") or {}
        items = [i.get("text", "") for i in self.store.all("items", owner) if i.get("status") == "active" and i.get("text")]
        return {
            "trip_id": rec.trip_id,
            "title": plan.get("title") or rec.title,
            "dates": f"{plan.get('start', '')} – {plan.get('end', '')}",
            "constraints": items[:15],
        }

    def create_unified_mcp_app(self, oauth_login: OAuthLoginService) -> ASGIApp:
        """Mount the real 7-tool Tripwright MCP server with per-request owner+trip isolation."""
        server = create_server(self.service, local_user=None, manage_jobs=False)
        transport = server.streamable_http_app(
            stateless_http=True,
            json_response=True,
            max_request_body_size=1024 * 1024,
            transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
        )
        workspace = self

        async def say_when_no_trip_yet(ctx, call_next):
            """Reading the trip before there is one answers with what to do next, not an error or a bare null."""
            result = await call_next(ctx)
            params = ctx.params if ctx.method == "tools/call" and isinstance(ctx.params, dict) else {}
            asked = params.get("arguments") or {}
            reads_trip = (params.get("name") == "explain" and not asked.get("record_id")) or (
                params.get("name") == "state" and asked.get("view", "current") in ("current", "plan", "day", "trips", "history"))
            if not reads_trip or workspace.service.versions.current(request_user.get()).get("plan"):
                return result
            found = {} if result.get("isError") else result.get("structuredContent") or {}
            answer = {"next_step": _NO_TRIP_YET, **found}
            text = json.dumps(answer, ensure_ascii=False)
            return {**result, "isError": False, "content": [{"type": "text", "text": text}], "structuredContent": answer}

        # The SDK's own hook for wrapping calls; create_server does not take it as an argument.
        server._lowlevel_server.middleware.append(say_when_no_trip_yet)

        class UnifiedProtectedMCP:
            router = transport.router

            async def __call__(self, scope, receive, send):
                if scope["type"] != "http":
                    return await transport(scope, receive, send)
                request = Request(scope, receive)
                claims, err = oauth_login.authenticate_bearer(request, required_scopes=("trip:read",))
                if err is not None:
                    return await err(scope, receive, send)

                raw_body = await request.body()
                if scope.get("method") == "POST" and raw_body:
                    try:
                        rpc = json.loads(raw_body.decode("utf-8"))
                    except Exception:
                        rpc = None
                    if isinstance(rpc, dict) and rpc.get("method") == "tools/call":
                        tool_name = (rpc.get("params") or {}).get("name")
                        if tool_name not in ("state", "explain") and "trip:write" not in claims.scopes:
                            _, err = oauth_login.authenticate_bearer(request, required_scopes=("trip:read", "trip:write"))
                            return await err(scope, receive, send)

                sent = False

                async def replay_receive():
                    nonlocal sent
                    if not sent:
                        sent = True
                        return {"type": "http.request", "body": raw_body, "more_body": False}
                    return {"type": "http.request", "body": b"", "more_body": False}

                qs = parse_qs(scope.get("query_string", b"").decode("utf-8", "replace"))
                requested_trip = (
                    (qs.get("trip") or [""])[0].strip()
                    or request.headers.get("x-tripwright-trip-id", "").strip()
                )
                if requested_trip:
                    rec = workspace.index.get(claims.user_id, requested_trip)
                    if rec is None:
                        resp = JSONResponse(
                            {"error": "trip_not_found", "detail": "Requested trip is not owned by this account"},
                            status_code=404,
                            headers=private_headers(),
                        )
                        return await resp(scope, receive, send)
                    trip_id = rec.trip_id
                else:
                    active = workspace.index.active_for(claims.user_id)
                    trip_id = active.trip_id if active else _FIRST_TRIP_ID

                tenant = workspace._tenant_key(claims.user_id, trip_id)
                token = request_user.set(tenant)
                try:
                    await transport(scope, replay_receive, send)
                finally:
                    request_user.reset(token)
                    plan = workspace.service.versions.current(tenant).get("plan") or {}
                    if plan and workspace.index.get(claims.user_id, trip_id) is None:
                        workspace.index.register(claims.user_id, trip_id, plan.get("title") or trip_id)
                    elif plan:
                        workspace.index.touch(claims.user_id, trip_id, title=plan.get("title"))

        return UnifiedProtectedMCP()


def render_dashboard_html(user: dict[str, Any], trips: list[dict[str, Any]]) -> str:
    e = html.escape
    cards = []
    for t in trips:
        cards.append(
            f'<article class="trip-card"><h3><a href="/trips/{e(t["trip_id"])}">{e(t["title"])}</a></h3>'
            f'<p class="muted">版本 <strong>V{int(t.get("version", 0))}</strong> · '
            f'{e(str(t.get("start") or ""))} – {e(str(t.get("end") or ""))} · '
            f'共 {int(t.get("days_count", 0))} 天 · ID <code>{e(t["trip_id"])}</code></p>'
            f'<div class="links"><a class="btn primary" href="/trips/{e(t["trip_id"])}">打开行程与 AI 修改</a>'
            f'<a class="btn" href="/app/?trip={e(t["trip_id"])}">互动壳视图</a></div></article>'
        )
    trips_html = "".join(cards) or '<p class="muted">还没有私有行程，先在下方新建一个吧。</p>'
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>我的行程 · TripWright</title>
<style>
*{{box-sizing:border-box}}body{{margin:0;background:#f5f3ee;color:#1f3a52;font:16px/1.6 system-ui,-apple-system,sans-serif;overflow-wrap:anywhere}}
main{{max-width:880px;margin:0 auto;padding:20px}}header{{display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap;margin-bottom:20px}}
.card,.trip-card{{background:#fff;border:1px solid #ddd7cc;border-radius:12px;padding:20px;margin:14px 0}}
.muted{{color:#5a6a78;font-size:14px}}.links{{display:flex;flex-wrap:wrap;gap:10px;margin-top:12px}}
form.create{{display:grid;gap:12px}}.row2{{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:12px}}
label{{display:grid;gap:4px;font-size:14px;font-weight:600}}input,textarea{{width:100%;padding:10px 12px;border:1px solid #cfc7ba;border-radius:8px;font:inherit}}
.btn{{display:inline-block;padding:9px 15px;border-radius:8px;border:1px solid #1f3a52;background:#fff;color:#1f3a52;font:inherit;font-weight:600;cursor:pointer;text-decoration:none}}
.btn.primary{{background:#1f3a52;color:#fff}}
</style></head><body><main>
<header>
  <div><strong>TripWright 独立云工作台</strong> · <span data-current-user="{e(user['user_id'])}">{e(user['display_name'])}</span></div>
  <form method="post" action="/auth/logout"><button type="submit" class="btn">退出登录</button></form>
</header>
<section><h2>我的私有行程（仅当前账号可见）</h2>{trips_html}</section>
<section class="card">
  <h2>新建行程</h2>
  <form class="create" method="post" action="/trips/new" data-create-trip-form="1">
    <label>行程标题<input name="title" placeholder="例如：阿尔卑斯冬日三日行" required></label>
    <div class="row2">
      <label>开始日期<input name="start" type="date" value="2027-02-08" required></label>
      <label>结束日期<input name="end" type="date" value="2027-02-10" required></label>
    </div>
    <div class="row2">
      <label>区域（逗号分隔）<input name="areas" value="维也纳, 阿尔卑斯"></label>
      <label>旅伴称呼<input name="traveler_name" value="{e(user['display_name'])}"></label>
    </div>
    <label>首日初步想法（可选）<textarea name="initial_note" rows="2" placeholder="例如：上午抵达，下午市区散步"></textarea></label>
    <div><button type="submit" class="btn primary">创建行程（写入核心引擎 V1）</button></div>
  </form>
</section>
</main></body></html>"""


def render_trip_detail_html(user: dict[str, Any], detail: dict[str, Any]) -> str:
    e = html.escape
    plan = detail.get("plan") or {}
    days_html = []
    for d in plan.get("days") or []:
        blks = []
        for p in (d.get("plans") or [])[:1]:
            for tr in p.get("tracks") or []:
                for b in tr.get("blocks") or []:
                    blks.append(f'<li><code>{e(str(b.get("start") or ""))}</code> {e(str(b.get("text") or ""))}</li>')
        days_html.append(
            f'<article class="day"><h3>{e(str(d.get("date") or ""))} · {e(str(d.get("title") or ""))}</h3>'
            f'<ul>{"".join(blks) or "<li>待安排</li>"}</ul></article>'
        )
    req_html = "".join(f'<li>{e(str(i.get("text") or ""))}</li>' for i in detail.get("items") or [])
    cv_html = "".join(
        f'<a class="btn" href="{e(c["hosted_path"])}">{e(str((c.get("title") or {}).get("zh") or c["slug"]))}</a>'
        for c in detail.get("canvases") or []
    )
    tid = detail["trip_id"]
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{e(detail['title'])} · V{int(detail['version'])} · TripWright</title>
<style>
*{{box-sizing:border-box}}body{{margin:0;background:#f5f3ee;color:#1f3a52;font:16px/1.6 system-ui,-apple-system,sans-serif;overflow-wrap:anywhere}}
main{{max-width:880px;margin:0 auto;padding:20px}}header{{display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap;margin-bottom:16px}}
.card,.day{{background:#fff;border:1px solid #ddd7cc;border-radius:12px;padding:18px;margin:12px 0}}
.muted{{color:#5a6a78;font-size:14px}}.links{{display:flex;flex-wrap:wrap;gap:10px;margin:12px 0}}
form.edit{{display:grid;gap:10px}}label{{display:grid;gap:4px;font-size:14px;font-weight:600}}
input,textarea{{width:100%;padding:10px 12px;border:1px solid #cfc7ba;border-radius:8px;font:inherit}}
.btn{{display:inline-block;padding:9px 15px;border-radius:8px;border:1px solid #1f3a52;background:#fff;color:#1f3a52;font:inherit;font-weight:600;cursor:pointer;text-decoration:none}}
.btn.primary{{background:#1f3a52;color:#fff}}ul{{margin:8px 0 0;padding-left:20px}}
</style></head><body><main>
<header>
  <div><a href="/">← 返回我的行程</a> · <strong>{e(user['display_name'])}</strong></div>
  <form method="post" action="/auth/logout"><button type="submit" class="btn">退出登录</button></form>
</header>
<h1>{e(detail['title'])}</h1>
<p class="muted">当前版本：<strong data-trip-version="V{int(detail['version'])}">V{int(detail['version'])}</strong> · 行程 ID <code>{e(tid)}</code> · <code>{e(str(plan.get('start') or ''))} – {e(str(plan.get('end') or ''))}</code></p>
<div class="links">{cv_html}<a class="btn primary" href="/app/?trip={e(tid)}">打开互动壳 /app/</a></div>
<section class="card">
  <h2>AI 修改行程（经核心引擎 turn → propose → commit 升版本）</h2>
  <form class="edit" method="post" action="/trips/{e(tid)}/ai-edit" data-ai-edit-form="1">
    <label>告诉 AI 你想怎么改<textarea name="instruction" rows="2" placeholder="例如：把第 1 天改成上午室内抱石热身，并生成抱石专题页" required></textarea></label>
    <label>新增行程偏好/约束（可选）<input name="add_requirement" placeholder="例如：每天不要早于 9 点出发"></label>
    <div><button type="submit" class="btn primary">执行 AI 修改并提交新版本</button></div>
  </form>
</section>
<section><h2>当前日程（V{int(detail['version'])}）</h2>{''.join(days_html)}</section>
{f'<section class="card"><h2>已记录偏好与约束</h2><ul>{req_html}</ul></section>' if req_html else ''}
</main></body></html>"""
