"""An entirely fictional public fixture. No user workspace is read to build the demo."""
from __future__ import annotations

from tripwright.genui.compiler import CompiledPage, compile_pagedoc
from tripwright.genui.guard import PriceLedger
from tripwright.platform.copy_bridge import CopyBridge
from tripwright.platform.hosting import ShortLinkRegistry
from tripwright.ports.storage import StoragePort
from tripwright.site.islands import render_canvas_pages

TRIP_ID = "vienna-alps-demo"
OWNER = "staging-demo"
TITLE = "维也纳抱石 × 阿尔卑斯双雪场 · 虚构五日行"
GYMS = [
    ("nord", "Boulderbar Nord", "北岸", "蓝线到河湾站，步行 4 分钟", "缓坡与大把手，适合初次抱石", 1450, 350),
    ("sud", "Blockfabrik Süd", "南城", "橙线到旧厂站，步行 7 分钟", "中级斜壁，适合练脚法", 1350, 450),
    ("west", "Kletterhalle West", "西丘", "绿线到松林站，换乘接驳车", "高难屋檐，适合进阶搭档", 1650, 300),
]
DEFAULTS = ("stuhleck", "semmering", "nord")


def build_snapshot() -> dict:
    prices = {"stuhleck": ("Stuhleck 日票", 5150), "semmering": ("Semmering 日票", 4750),
              "ski": ("雪具日租", 2300)}
    for key, name, _, _, _, ticket, shoes in GYMS:
        prices[key] = (name, ticket)
        prices[key + "_shoes"] = (name + " 租鞋", shoes)
    fares, evidence = {}, []
    for key, (label, amount) in prices.items():
        fid, eid = "fare_" + key, "ev_" + key
        url = f"https://winter.example/{key}"
        fares[fid] = dict(id=fid, label=label, amount_minor=amount, currency="EUR", evidence_id=eid, url=url)
        evidence.append(dict(id=eid, source="冬旅手册（虚构）", type="fare", claim=label, url=url,
                             quote=f"{label} · 模拟票种已核对", counts_as_checked=True,
                             target={"fare_id": fid}, structured_price=fares[fid]))
    days = []
    for day, key in enumerate((None, *DEFAULTS, None), 1):
        block = dict(id=f"stop-{day}", text="抵达维也纳" if day == 1 else "返程")
        if key:
            block.update(text=prices[key][0], fare="fare_" + key, evidence_ids=["ev_" + key])
        days.append(dict(date=f"2027-02-{day + 7:02}", blocks=[block]))
    return dict(
        id=TRIP_ID, trip_id=TRIP_ID, title=TITLE, travelers=["Lina", "Jonas"],
        plan=dict(days=days, bookings=[dict(id="tickets", what="雪票、入场与租赁", fares=list(fares.values()))]),
        fares=fares, evidence=evidence,
        items=[dict(id="climb", text="找适合新手的市区抱石馆", status="active", kind="preference")],
        decisions=[dict(id="slopes", question="去哪滑雪", choice="各体验一天 Stuhleck 和 Semmering")],
        usages=[dict(item_id="climb", block_ids=["stop-4"], status="used"),
                dict(item_id="slopes", block_ids=["stop-2", "stop-3"], status="used")],
        pending_checks=[dict(id="food", text="午餐费用仍需核对", block_id="stop-2")],
    )


def _budget():
    options = [dict(id=key, label=label, fare_id="fare_" + key) for key, label in
               zip(DEFAULTS, ("Stuhleck", "Semmering", "市区抱石"))]
    days = [dict(day=f"2027-02-{n + 7:02}", label=f"Day {n}", control_key=f"day{n}",
                 default_option=key, options=options) for n, key in enumerate(DEFAULTS, 2)]
    lines = [dict(label=label, fare_id=key) for key, label in
             (("fare_stuhleck", "Stuhleck 日票"), ("fare_semmering", "Semmering 日票"),
              ("fare_nord", "抱石单次"), ("fare_ski", "雪具日租"))]
    lines.append(dict(label="午餐 / 人 / 天", assumption_key="lunch"))
    return dict(
        slug=TRIP_ID, kind="module", title=TITLE,
        summary="Lina 和 Jonas 在 2 月 8–12 日出行。调整中间三天的活动，比较门票、雪具和午餐合计。",
        controls=[dict(key=key, label=label, type="slider", default=2, min=low, max=6)
                  for key, label, low in (("people", "同行人数", 1), ("renters", "租雪具人数（不超过同行人数）", 0))],
        assumptions=dict(lunch=dict(label="午餐", amount_minor=1250, currency="EUR")),
        formulas={
            "ski_days": " + ".join(f"if_else(day{n} == fare_nord, 0, 1)" for n in (2, 3, 4)),
            "rental": "min(people, renters) * ski_days * fare_ski",
            "total": "people * ((day2 + lunch) + (day3 + lunch) + (day4 + lunch)) + rental",
        },
        blocks=[dict(type="budget_calc", title="三天活动预算 · 票价均为虚构", daily_defaults=days,
                     currency="EUR", winner_mode="none",
                     scenarios=[dict(id="trip", label="全员合计（下列为单价）", formula_ref="total",
                                     breakdown=lines)])],
    )


def _documents():
    cards = [dict(id=key, name=name, area=area, entry_fare_id="fare_" + key,
                  rental_fare_id=f"fare_{key}_shoes", transit=transit, highlights=[grade, "现场可租攀岩鞋"],
                  recommended=key == "nord", recommend_reason="新手友好，换乘少" if key == "nord" else None)
             for key, name, area, transit, grade, _, _ in GYMS]
    return [
        _budget(),
        dict(slug="vienna-bouldering", kind="topic", title="维也纳三家抱石馆（虚构）",
             summary="按难度、交通与租鞋费用选馆。第一次抱石，推荐北岸的 Boulderbar Nord。",
             blocks=[dict(type="spot_cards", title="选一条适合自己的线路", cards=cards)]),
        dict(slug="evidence-graph", kind="graph", title="需求与证据溯源",
             summary="切换泳道与大纲，查看哪项安排已有依据，哪项还要核价。",
             blocks=[dict(type="evidence_graph", title="五日行核验记录")]),
        dict(slug="passcode-demo", kind="topic", title="旅伴集合卡", pin_nav=False,
             summary="虚构旅伴的口令演示",
             blocks=[dict(type="markdown_note", body="Lina 和 Jonas 在冬日广场的蓝色钟楼下集合。"),
                     dict(type="spot_cards", title="集合后去抱石", cards=cards[:1])]),
    ]


def seed_staging(store: StoragePort, registry: ShortLinkRegistry, bridge: CopyBridge) -> dict[str, CompiledPage]:
    snapshot = build_snapshot()
    ledger = PriceLedger.from_dict(dict(fares=snapshot["fares"], evidence={e["id"]: e for e in snapshot["evidence"]}))
    pages = [compile_pagedoc(doc, ledger, trip_snapshot=snapshot, trip_id=TRIP_ID) for doc in _documents()]
    public = pages[:-1]
    meta = dict(trip_id=TRIP_ID, title={"zh": TITLE, "en": "Vienna & the Alps · Fictional demo"})
    html = render_canvas_pages(public, trip_meta=meta)
    html.update(render_canvas_pages([pages[-1]], trip_meta=meta))
    for page in pages:
        if registry.get(page.slug):
            continue
        content = html[page.slug + ".html"].replace('href="index.html"', 'href="/"')
        for other in pages:
            content = content.replace(f'href="{other.slug}.html"', f'href="/t/{other.slug}"')
        protected = page.slug == "passcode-demo"
        registry.register(slug=page.slug, title=page.title["zh"], trip_id=TRIP_ID, owner_user_id=OWNER,
                          html_content=content, visibility="passcode" if protected else "public",
                          passcode="alps2027" if protected else None)
    with store.transaction():
        store.put("versions", OWNER, snapshot)
        for page in public:
            store.put("canvases", OWNER, dict(id=page.slug, slug=page.slug, trip_id=TRIP_ID,
                                              title=page.title, render_ir=page.render_ir))
    if not bridge.list_pending(OWNER, TRIP_ID):
        bridge.record_import(OWNER, TRIP_ID, "出发前请核对雪场接驳车的末班时间。")
    return {page.slug: page for page in pages}
