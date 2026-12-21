"""Compile a private, read-only workspace projection into the existing cloud catalog."""
from __future__ import annotations

import hashlib
import html
import json
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tripwright.genui.compiler import CompiledPage, compile_pagedoc
from tripwright.genui.evidence_graph import _is_ai_noise, build_evidence_graph
from tripwright.genui.guard import PriceLedger
from tripwright.platform.copy_bridge import CopyBridge
from tripwright.platform.hosting import ShortLinkRegistry
from tripwright.platform.workspace_source import (
    WorkspaceSource, iso_date, price_rows, sanitize_private_text,
)
from tripwright.ports.storage import StoragePort
from tripwright.site.islands import render_canvas_pages
from tripwright.site.privacy import PUBLIC_BLOCKS, REDACTED_BLOCKS, Policy, scan_text

__all__ = ["WorkspacePreviewResult", "load_workspace_preview", "sanitize_private_text"]


@dataclass
class WorkspacePreviewResult:
    trip_id: str
    owner: str
    trip_meta: dict[str, Any]
    catalog: dict[str, CompiledPage]
    landing_html: str
    privacy_report: dict[str, int]
    summary: dict[str, Any]


_LABELS = {
    "entry": "门票", "adult": "成人票", "student": "学生票", "single": "单次票",
    "student_return": "学生往返", "adult_return": "成人往返", "student_day": "学生日票",
    "adult_day": "成人日票", "ski_day": "雪具日租", "helmet_day": "头盔日租",
    "snowboard_day": "单板日租", "ski_week": "雪具周租", "snowboard_week": "单板周租",
    "first_day": "首日", "next_days": "续日", "beginner_area_student": "初学区学生票",
    "student_nonresident": "外地学生票", "youth": "青年票", "combo": "联票",
}


def _tokens(text):
    text = unicodedata.normalize("NFKC", text).casefold()
    words = set(re.findall(r"[a-z0-9]+", text))
    words.update(re.findall(r"(?=([\u3400-\u9fff]{2}))", text))
    return words


def _fare_score(plan, fare):
    beginner = {"初学", "新手", "beginner", "mini"}
    student = {"学生", "student"}
    regular = {"全山", "日票", "day"}
    score = 5 * len(plan & fare)
    if fare & beginner:
        score += 30 if plan & beginner else -25 if plan & regular else 0
    elif plan & regular and fare & regular:
        score += 8
    if plan & student and fare & student:
        score += 12
    return score


def _blocks(day):
    yield from day.get("anchors") or []
    yield from day.get("blocks") or []
    for plan in (day.get("plans") or [])[:1]:
        for track in plan.get("tracks") or []:
            yield from track.get("blocks") or []


def _preview_graph(snapshot):
    graph = build_evidence_graph(snapshot)
    # A shared topic is useful for browsing but never evidence of fulfilment.
    topics = re.compile(r"抱石|攀岩|滑雪|雪场|雪具|缆车|游泳|徒步|教堂|博物馆|机场|航班|火车|巴士|公交|地铁|行李|早餐|午餐|晚餐|散步")
    plans = [n for n in graph["nodes"] if n["kind"] == "plan_item"]
    for node in graph["nodes"]:
        if node["kind"] != "requirement" or node.get("status") == "satisfied":
            continue
        words = set(topics.findall(node["label"]))
        matches = [p for p in plans if words.intersection(topics.findall(p["label"]))]
        for plan in matches[:3]:
            graph["edges"].append(dict(source=plan["id"], target=node["id"], relation="related"))
    # The generic builder attaches unscoped checks to the first plan for display.
    # A workspace check without an explicit target belongs only in the open list.
    standalone = {c["id"] for c in snapshot["pending_checks"] if not c.get("target")}
    graph["edges"] = [e for e in graph["edges"] if e["target"] not in standalone]
    return graph


class _Projection:
    def __init__(self, source):
        self.src = source
        self.clean = source.clean
        self.evidence = {}
        self.ev_ids = {}
        self.by_id = {e["id"]: e for e in source.evidence if e.get("id")}
        self.by_place = defaultdict(list)
        for ev in source.evidence:
            target = ev.get("target") or {}
            for key in ("place_id", "booking_id", "fare_id", "block_id"):
                ref = ev.get(key) or target.get(key)
                if ref:
                    self.by_place[ref].append(ev)
        self.places = {p["id"]: p for p in source.places}
        self.refs = {key: f"spot{i}" for i, key in enumerate(self.places)}
        self.fares = {}
        self.options = defaultdict(list)
        self.categories = {}
        self.fare_tokens = {}
        self.rentals = []
        self.rows = []
        self.plan = []
        self.cards = []
        self.reminders = []
        self.block_refs = {}
        self.currency, prices = price_rows(source)
        for row, key, amount, raw in prices:
            self._fare(row, key, amount, raw)
        for p in source.places:
            self._card(p)
        for b in source.bookings:
            text = self.clean(b.get("what"))
            if text:
                refs = " ".join(f":fare[{fid}]" for fid in self.options[b.get("id")])
                self.reminders.append(f"{iso_date(b.get('date'))} {text} {refs}".strip())
        for day in source.days:
            self._day(day)

    def _proof(self, row, kind, claim, raw=None):
        raw = raw or {}
        hours = row.get("hours_source") or {} if kind == "opening_hours" else {}
        ev = self.by_id.get(raw.get("evidence_id") or hours.get("evidence_id") or row.get("evidence_id"))
        if not ev:
            candidates = self.by_place[raw.get("id")] + self.by_place[row.get("id")]
            ev = next((e for e in candidates if e.get("type") == kind or
                       (kind == "fare" and e.get("type") == "price")), None)
        if ev and not raw.get("estimated"):
            return self._record(ev, claim)
        price = row.get("price")
        checked = row.get("checked") or (price.get("checked") if isinstance(price, dict) else None)
        label = "待订清单" if "what" in row else "地点记录"
        if raw.get("estimated"):
            label += " · 估算"
        return self._record(dict(source=label, fetched_at=checked, type=kind, url=self.src.link(row),
                                 counts_as_checked=bool(checked) and not raw.get("estimated")), claim)

    def _record(self, ev, fallback):
        original = ev.get("id")
        eid = self.ev_ids.get(original) if original else None
        if eid:
            return eid
        eid = f"proof{len(self.evidence)}"
        if original:
            self.ev_ids[original] = eid
        checked = (bool(ev.get("counts_as_checked")) and ev.get("quote_found") is not False
                   and ev.get("read_from") != "search_snippet")
        self.evidence[eid] = dict(
            id=eid, source=self.clean(ev.get("source"), 64) or "行程核验记录",
            type=self.clean(ev.get("type")) or "web", url=self.src.link(ev),
            claim=self.clean(ev.get("claim")) or fallback, counts_as_checked=checked,
            fetched_at=iso_date(ev.get("fetched_at")) or None, stale=bool(ev.get("stale")) or not checked,
        )
        return eid

    def _fare(self, row, key, amount, raw):
        name = self.clean(row.get("name") or row.get("what"), 42)
        if not name:
            return
        label = name + " · " + self.clean(_LABELS.get(key, key.replace("_", " ")), 32)
        if raw.get("estimated"):
            label += "（估算）"
        eid = self._proof(row, "fare", label, raw)
        proof = self.evidence[eid]
        fid = f"fare_{len(self.fares)}"
        self.fares[fid] = dict(id=fid, label=label, amount_minor=amount, currency=self.currency,
                               evidence_id=eid, url=proof["url"], stale=proof["stale"])
        self.options[row.get("id")].append(fid)
        self.categories[fid] = row.get("kind")
        self.fare_tokens[fid] = _tokens(key + " " + label)
        if row.get("kind") == "rental" or re.search(r"rental|租赁|日租|租鞋", key + label, re.I):
            self.rentals.append(fid)

    def _card(self, place):
        pid = place["id"]
        name = self.clean(place.get("name") or place.get("name_local"), 64)
        ids = self.options[pid]
        hours = self.clean(place.get("hours"))
        if not name or not (ids or hours and (place.get("checked") or place.get("hours_source"))):
            return
        entry = next((f for f in ids if f not in self.rentals), None)
        rental = next((f for f in ids if f in self.rentals), None)
        notes = [self.clean(place.get(k), 90) for k in ("reason", "notes")]
        notes += [self.fares[f]["label"].split(" · ")[-1] for f in (entry, rental) if f]
        self.cards.append(dict(
            id=self.refs[pid], name=name, area=self.clean(place.get("area")) or "—",
            entry_fare_id=entry, rental_fare_id=rental, hours_text=hours or None,
            hours_evidence_id=self._proof(place, "opening_hours", hours) if hours else None,
            highlights=[n for n in notes if n], url=self.src.link(place),
        ))

    def _day(self, day):
        date = iso_date(day["date"])
        blocks, points, choices = [], [], []
        for block in _blocks(day):
            pid = block.get("place")
            if pid in self.src.hidden or _is_ai_noise(block):
                continue
            place = self.places.get(pid, {})
            label = self.clean(block.get("text"), 240) or self.clean(place.get("name"))
            if not label:
                continue
            start = str(block.get("start") or block.get("time"))
            if re.fullmatch(r"\d\d?:\d\d", start):
                label = start + " " + label
            points.append(label)
            ids = self.options[pid] + self.options[block.get("booking")]
            choices.extend(ids)
            linked = [self.by_id[k] for k in block.get("evidence_ids") or [] if k in self.by_id]
            linked.extend(e for e in self.by_place[block.get("id")]
                          if not e.get("date") or iso_date(e["date"]) == date)
            proofs = [self._record(e, label) for e in linked[:3]]
            if ids:
                proofs.append(self.fares[ids[0]]["evidence_id"])
            bid = f"day{len(self.plan)}block{len(blocks)}"
            if block.get("id"):
                self.block_refs[block["id"]] = bid
            blocks.append(dict(id=bid, text=label, place=self.refs.get(pid), evidence_ids=list(dict.fromkeys(proofs))))
        title = self.clean(day.get("title"), 90) or "当日安排"
        if not blocks:
            blocks.append(dict(id=f"day{len(self.plan)}", text=title))
        for booking in self.src.bookings:
            if iso_date(booking.get("date")) == date:
                choices += self.options[booking.get("id")]
        self.plan.append(dict(date=date, blocks=blocks))
        self.rows.append((date, title, self.clean(day.get("area")) or "—",
                          " → ".join(points) or self.clean(day.get("notes")) or "待安排", choices))

    def snapshot(self, trip_id, title):
        items = []
        kinds = ["constraint", "goal", "preference", "requirement"]
        for item in self.src.items:
            if item.get("status") != "active" or item.get("kind") not in kinds or item.get("internal"):
                continue
            text = self.clean(item.get("text"), 160)
            if not text or re.search(r"\b(?:MCP|AI|agent|API|CLI|YAML)\b|工具调用|提示词|模型|工作流", text, re.I):
                continue
            hint = (item.get("scope") or {}).get("place")
            ids = [self.block_refs[b] for b in item.get("block_ids") or [] if b in self.block_refs]
            if hint in self.refs:
                ids.append(self.refs[hint])
            items.append(dict(id=f"need{len(items)}", text=text, status="active", kind=item["kind"], block_ids=ids))
        items.sort(key=lambda i: (not i["block_ids"], kinds.index(i["kind"])))
        checks = []
        for check in self.src.checks:
            if check.get("status") not in ("open", "pending", "active", "due"):
                continue
            question = self.clean(check.get("question") or check.get("text"))
            if question:
                checks.append(dict(id=f"check{len(checks)}", question=question,
                                   target=self.block_refs.get(check.get("block_id"))))
        bookings = [dict(id=f"ticket{i}", what=self.clean(b.get("what")), date=iso_date(b.get("date")),
                         fares=[self.fares[f] for f in self.options[b.get("id")]])
                    for i, b in enumerate(self.src.bookings) if self.clean(b.get("what"))]
        return dict(id=trip_id, trip_id=trip_id, title=title, items=items[:24], pending_checks=checks,
                    plan=dict(days=self.plan, bookings=bookings), fares=self.fares, evidence=list(self.evidence.values()))

    def documents(self, slug, people, snapshot):
        schedule = [dict(id=f"row{i}", label=date, cells=dict(area=area, theme=title, detail=detail))
                    for i, (date, title, area, detail, _) in enumerate(self.rows)]
        columns = [dict(key=k, label=v) for k, v in (("area", "区域"), ("theme", "主题"), ("detail", "行程要点"))]
        return [
            self._budget(slug, people),
            dict(slug=slug + "-spots", title="地点与场馆", kind="topic", summary="对照票种、营业时间与来源，出发前请复查。",
                 blocks=[dict(type="spot_cards", cards=self.cards, title="地点速览") if self.cards
                         else dict(type="markdown_note", body="暂无票价或开放时间记录。")]),
            dict(slug=slug + "-schedule", title="每日行程", kind="topic", summary="按日期查看主要安排和待订票务。",
                 blocks=[dict(type="comparison_table", title="逐日安排", columns=columns, rows=schedule),
                         dict(type="markdown_note", title="待订与现场购票",
                              body="\n".join(self.reminders) or "暂无待订记录。")]),
            dict(slug=slug + "-evidence", title="需求与证据", kind="graph", summary="同主题的安排可联动查看，只有明确关联的需求才计为已满足。",
                 blocks=[dict(type="evidence_graph", title="核验记录", graph=_preview_graph(snapshot))]),
        ]

    def _budget(self, slug, people):
        days = []
        frequency = Counter(f for *_, matches in self.rows for f in matches)
        active = [f for f in self.fares if f not in self.rentals]
        selected = sorted(self.rows, key=lambda row: not any(f in active for f in row[4]))[:10]
        for date, title, _, detail, matches in sorted(selected):
            # Keep each activity's primary instruction, excluding subsequent fallback sentences.
            plan = _tokens(title)
            for activity in detail.split(" → "):
                plan.update(_tokens(activity.partition("。")[0]))
            default = max((fid for fid in matches if fid in active),
                          key=lambda fid: _fare_score(plan, self.fare_tokens[fid]), default="rest")
            category = self.categories.get(default)
            options = sorted(active, key=lambda f: (f != default, f not in matches,
                                                     self.categories[f] != category, -frequency[f]))[:6]
            choices = [dict(id=f, label=self.fares[f]["label"], fare_id=f) for f in options]
            choices.append(dict(id="rest", label="当日休息 / 不计费", assumption_key="rest"))
            days.append(dict(day=date, label=title, control_key=f"day{len(days)}",
                             default_option=default, options=choices))
        controls = [dict(key="people", label="同行人数", type="slider", default=min(6, max(1, people)), min=1, max=6)]
        terms = [d["control_key"] for d in days]
        rental = next((fid for fid in self.rentals if "雪具日租" in self.fares[fid]["label"]), None)
        if not rental:
            rental = next((f for f in self.rentals if not re.search("周租|week", self.fares[f]["label"])), None)
        if rental:
            controls.append(dict(key="rental_days", type="slider", default=0, min=0, max=len(self.plan),
                                 label=self.fares[rental]["label"] + " · 天数"))
            terms.append("rental_days * " + rental)
        total = "people * (" + " + ".join(terms) + ")"
        lines = [dict(fare_id=fid, label=fare["label"]) for fid, fare in self.fares.items()]
        return dict(slug=slug, title="活动预算", kind="module", controls=controls,
                    summary="每天选一项，合计只算所选费用。下方列出可参考的单价，估算项请复核。",
                    assumptions=dict(rest=dict(label="休息", amount_minor=0, currency=self.currency)),
                    formulas=dict(total=total),
                    blocks=[dict(type="budget_calc", title="按天选活动", daily_defaults=days,
                                 currency=self.currency, winner_mode="none",
                                 scenarios=[dict(id="trip", label="全员合计", formula_ref="total", breakdown=lines)])])


def _opaque_hex(value: str) -> str:
    # Preserve all bits, but never generate a run of digits resembling an order number.
    return value.translate(str.maketrans("0123456789", "ghijklmnop"))


def _landing(meta, pages):
    links = "".join(f'<a href="/t/{page.slug}"><strong>{html.escape(page.title["zh"])}</strong>'
                    f'<br>{html.escape(page.render_ir["summary"]["zh"])}</a>' for page in pages)
    title = html.escape(meta["title"]["zh"])
    version_tag = f" · {html.escape(meta['version_label'])}" if meta.get("version_label") else ""
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{title} · TripWright</title>
<style>body{{margin:0 auto;padding:24px;max-width:880px;color:#1f3a52;background:#f5f3ee;
font:16px/1.55 system-ui;overflow-wrap:anywhere}}header{{display:flex;justify-content:space-between}}
button,a{{font:inherit;cursor:pointer;color:inherit}}button{{border:none;background:none;text-decoration:underline}}
nav{{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,320px),1fr));gap:16px;margin:24px 0}}
a{{display:inline-block;background:white;border-radius:10px;border:1px solid #ddd7cc;text-decoration:none;padding:18px}}
a:hover,a:focus{{border-color:#b85a2b}}strong{{font-size:20px}}main>a{{color:white;background:#1f3a52}}
p{{color:#5a6a78}}</style><header><strong>TripWright</strong>
<form method="post" action="/_gate/logout"><button>退出锁定</button></form></header>
<main><p>私有口令预览 · 仅限本人查看{version_tag}</p><h1>{title}</h1><p>{html.escape(meta['dates'])}</p>
<a href="/app/">打开互动行程 →</a><nav>{links}</nav></main></html>"""


def _audit(value):
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    for blocks in (PUBLIC_BLOCKS, REDACTED_BLOCKS):
        findings = scan_text(text, Policy(blocks=blocks))
        if findings:
            raise ValueError(f"Preview blocked by privacy policy ({len(findings)} findings)")


def load_workspace_preview(trip_dir: Path, store: StoragePort, registry: ShortLinkRegistry,
                           bridge: CopyBridge) -> WorkspacePreviewResult:
    source = WorkspaceSource(trip_dir)
    # Opaque keys keep names and dates out of URLs, client storage keys and access logs.
    key = str(source.trip.get("id") or trip_dir.name).encode()
    slug = "trip-" + _opaque_hex(hashlib.sha256(key).hexdigest()[:12])
    owner = "workspace-preview"
    title = source.clean(source.trip.get("title")) or "我的行程"
    start = iso_date(source.trip.get("start")) or iso_date(source.days[0]["date"])
    end = iso_date(source.trip.get("end")) or iso_date(source.days[-1]["date"])
    meta = dict(trip_id=slug, title=dict(zh=title, en=title), start=start, end=end, dates=f"{start} – {end}")
    if source.version_number is not None:
        meta["version"] = source.version_number
        meta["version_label"] = f"V{source.version_number}"
        if source.version_committed_at:
            meta["updated_at"] = source.version_committed_at
    projection = _Projection(source)
    snapshot = projection.snapshot(slug, title)
    _audit(snapshot)
    _audit(meta)
    ledger = PriceLedger.from_dict(snapshot)
    for record in ledger.evidence.values():
        record["fetchedAt"] = record.get("fetched_at")
    docs = projection.documents(slug, len(source.trip.get("people") or []), snapshot)
    pages = [compile_pagedoc(doc, ledger, trip_snapshot=snapshot, trip_id=slug) for doc in docs]
    rendered = render_canvas_pages(pages, trip_meta=meta)
    landing = _landing(meta, pages)
    _audit(landing)
    content = {}
    for page in pages:
        body = rendered[page.slug + ".html"].replace('href="index.html"', 'href="/"')
        # The island uses this opaque version solely to scope local overrides.
        body = body.replace(f'data-spec-hash="{page.spec_hash}"',
                            f'data-spec-hash="{_opaque_hex(page.spec_hash)}"', 1)
        for other in pages:
            body = body.replace(f'href="{other.slug}.html"', f'href="/t/{other.slug}"')
        _audit(body)
        _audit(page.render_ir)
        content[page.slug] = body
    # Check the same summary that the authenticated bridge route will consume.
    summary = dict(trip_id=slug, title=title, dates=meta["dates"], preview=True,
                   constraints=[item["text"] for item in snapshot["items"][:15]])
    bridge.export_prompt_bundle(summary)
    if any(registry.get(page.slug) for page in pages):
        raise ValueError("Preview catalog is already registered")
    with store.transaction():
        store.put("versions", owner, snapshot)
        for page in pages:
            store.put("canvases", owner, dict(id=page.slug, slug=page.slug, trip_id=slug,
                                               title=page.title, render_ir=page.render_ir))
    for page in pages:
        registry.register(slug=page.slug, title=page.title["zh"], trip_id=slug, owner_user_id=owner,
                          html_content=content[page.slug], visibility="public")
    report = dict(public_hits=0, redacted_hits=0, days=len(source.days), fares=len(projection.fares),
                  spots=len(projection.cards), items=len(snapshot["items"]), evidence=len(snapshot["evidence"]))
    return WorkspacePreviewResult(slug, owner, meta, {p.slug: p for p in pages}, landing, report, summary)
