"""A turn pushes each literal match to its first RECALL_TEXT characters (service._recall). In the precision measurements
of 2026-12-12, an entry the user's question needed was cut that way: its text ended with "…" while recall.use called
found "in full", and two hosts (Haiku and Sonnet) answered that the repository held no travel time, although the whole
entry had it. A cut entry now ends with a mark, recall.use opens with the call that fetches the cut ones whole, and no
entry is dropped or shortened further (a recall kept wide, measured as worth its precision).

The trip, places and texts here are made up."""
import asyncio
import time

import pytest

from tripwright import recall
from tripwright import service as module
from tripwright.repo import workspace
from tripwright.storage import Store

# the walking time sits after the first RECALL_TEXT characters, as the travel time did in the measured question
LONG = ("奥斯陆虚构攀岩馆北区店在港口仓库二楼，场地有抱石区和顶绳区，周一到周五 10:00–23:00、周末 09:00–22:00 开，"
        "鞋子和粉袋可以在前台租，单次票成人 220 克朗、学生 180 克朗，十次卡 1900 克朗，储物柜投币，淋浴间在一楼，"
        "周三晚上有初学者课，要提前在网上报名，人多时排队约二十分钟；从示例酒店步行过去约 12 分钟，坐 2 路电车三站更快。")
LONG_EN = ("The made-up Oslo climbing gym, north branch, is on the second floor of a harbour warehouse with bouldering and "
           "top-rope walls; it opens 10:00-23:00 on weekdays and 09:00-22:00 at weekends, shoes and chalk can be rented at "
           "the desk, a single entry costs 220 kroner, lockers take coins, beginners' classes run on Wednesday evenings; "
           "from the example hotel it is a 12-minute walk, or three stops on tram 2.")


def seeded(service, plan, monkeypatch, when="2030-06-10T09:00:00+02:00"):
    monkeypatch.setenv("TRIPWRIGHT_NOW", when)
    monkeypatch.setenv("TRIPWRIGHT_NOW_SET_AT", str(time.time()))
    turn = service.turn("alice", "创建示例行程。", "seed")
    draft = service.propose("alice", ctx_id=turn["ctx_id"], base_version=0, plan=plan, idempotency_key="seed")
    service.commit("alice", draft["draft_id"], "seed", accept_unverified=True)
    return service


def web(service, claim, url="https://example.org/climb"):
    return asyncio.run(service.query("alice", "web_evidence", dict(url=url, quote="Open 10-23", claim=claim, type="place")))


def shown(turn):
    """Every recalled entry the turn puts in front of the host: the opening lines from the repository and recall.found."""
    lines = [dict(id=line["id"], text=line["text"]) for line in turn.get("opening_material") or [] if line.get("kind") == "recall"]
    return lines + [dict(id=entry["id"], text=entry["text"]) for entry in (turn.get("recall") or {}).get("found", [])]


@pytest.mark.parametrize("position", ["head", "middle", "tail"])
def test_short_marks_only_missing_ends_within_limit(position):
    before = "x" * 300
    after = "y" * 300
    text = {"head": "hall" + after, "middle": before + "hall" + after, "tail": before + "hall"}[position]
    expected = {"head": text[:239] + "…", "middle": "…" + text[240:478] + "…", "tail": "…" + text[240:]}
    assert recall.short(text, {"hall"}) == expected[position]


@pytest.mark.parametrize("language", ["zh", "en"])
@pytest.mark.parametrize("length", [80, 139, 240])
def test_already_cut_snippet_reserves_room_for_the_mark(language, length):
    text = "…" + "x" * (length - 1)
    mark = recall.CUT[language]
    room = module.RECALL_TEXT - len(mark)
    expected = text if length <= room else text[:room - 1] + "…"
    assert recall.pushed(text, module.RECALL_TEXT, language, already_cut=True) == (expected + mark, True)


@pytest.mark.parametrize("length", [recall.TEXT_LIMIT, recall.TEXT_LIMIT + 1])
def test_rank_flags_only_truncation_after_whitespace_normalization(length):
    from datetime import datetime, timezone

    text = "hall" + " " * 100 + "x" * (length - 5)
    entry = dict(found="web", id="hall", text=text, terms={"hall"}, in_force=True)
    [hit] = recall.rank([entry], {"hall"}, plan=None, at=datetime.now(timezone.utc), zone=None)["found"]
    if length > recall.TEXT_LIMIT:
        assert hit["truncated"] is True
    else:
        assert "truncated" not in hit


@pytest.fixture(params=["sqlite", "git"])
def recall_service(request, service, plan, tmp_path, monkeypatch):
    if request.param == "sqlite":
        yield seeded(service, plan, monkeypatch)
        return
    plan["id"] = "2030-06-demo"
    root = workspace.init(tmp_path / "repo", trip=plan["id"]).root
    repo = workspace.Repository(root, owner="alice")
    store = Store(repo.state_path)
    indexed = module.Tripwright(store, repository=repo, commit_wait=30)
    try:
        yield seeded(indexed, plan, monkeypatch)
    finally:
        indexed.committer.flush()
        indexed.jobs.stop()
        store.close()


@pytest.mark.parametrize("language, term", [("zh", "向日葵"), ("en", "climbzone")])
def test_tail_hit_leads_to_full_saved_text(recall_service, language, term):
    service = recall_service
    claim = "Entrance B. " + "Lockers near the desk. " * 14 + term + " Gate 7."
    item = dict(kind="preference", key="demo", quote=claim, text=claim, subject=["p1"], strength="prefer",
                source=dict(event="this"))
    saved = service.turn("alice", claim, "record", nature="user_verbatim", native_ref="fixture:demo",
                         record=dict(items=[item]))
    assert not saved["recorded"]["not_recorded"]
    if service.repository is not None:
        service.committer.flush()
    turn = service.turn("alice", term, "tail", scenario="quick")
    [entry] = [row for row in shown(turn) if term in row["text"]]
    text = entry["text"]
    assert text.startswith("…") and text.endswith("Gate 7." + recall.CUT[language])
    assert len(text) <= module.RECALL_TEXT
    block = turn["recall"]
    assert block["use"].startswith(module.RECALL_CUT[language].format(ids=[entry["id"]]))
    [hit] = [row for row in block["found"] if row["id"] == entry["id"]]
    assert "truncated" not in hit
    if service.repository is not None:
        assert hit["path"] and hit["commit"]
    hits = asyncio.run(service.query("alice", "saved", dict(text=term)))["evidence"]["value"]
    assert any(row.get("id") == entry["id"] for row in hits)
    assert all("truncated" not in row for row in hits)
    [value] = asyncio.run(service.query("alice", "saved", dict(ids=[entry["id"]])))["evidence"]["value"]
    assert value["text"] == claim


def test_cut_ids_keep_first_cut_order_without_duplicates(service, monkeypatch):
    hits = [dict(found="web", in_force=True, id=key, text="x" * length)
            for key, length in [("a", 5), ("b", 200), ("a", 200), ("b", 200), ("c", 5)]]
    monkeypatch.setattr(recall, "search", lambda *args, **kwargs: dict(found=hits, pool=dict(entries=[], scores={})))
    result = service._recall("alice", None, "hall", [], "2030-06-10T09:00:00+02:00", "event", "en")
    assert result["cut"] == ["b", "a"]


def test_a_long_text_is_cut_to_the_limit_with_the_mark_and_a_short_one_stays_whole():
    long = "一" * 300
    text, cut = recall.pushed(long, 140, "zh")
    assert cut and len(text) == 140 and text.endswith("…" + recall.CUT["zh"]) and text.startswith("一" * 100)
    text, cut = recall.pushed("x " * 200, 140, "en")
    assert cut and len(text) == 140 and text.endswith("… (cut)")
    # a text that fits is whole, without a mark, also when the mark would not have fitted beside it
    assert recall.pushed("二" * 140, 140, "zh") == ("二" * 140, False)
    assert recall.pushed("  a\n  b  ", 140, "en") == ("a b", False)
    assert recall.pushed(None, 140, "zh") == ("", False)


def test_a_cut_entry_says_so_and_recall_use_opens_with_the_call_that_fetches_it_whole(service, plan, monkeypatch):
    seeded(service, plan, monkeypatch)
    web(service, LONG)
    turn = service.turn("alice", "去攀岩馆要多久？", "q1", scenario="quick")
    [entry] = [entry for entry in shown(turn) if "攀岩馆" in entry["text"]]
    assert "（已截）" in entry["text"] and "12 分钟" not in entry["text"]
    use = turn["recall"]["use"]
    lead = module.RECALL_CUT["zh"].format(ids=f"['{entry['id']}']")
    assert use.startswith(lead) and use[len(lead):] == module.RECALL_USE["zh"]
    assert "cut" not in turn["recall"]  # the ids reach the host in the lead only
    # the call in the lead, filled in as it stands, brings the whole text back
    [value] = asyncio.run(service.query("alice", "saved", dict(ids=[entry["id"]])))["evidence"]["value"]
    assert "12 分钟" in value["claim"]


def test_in_english_the_mark_and_the_lead_are_english(service, plan, monkeypatch):
    seeded(service, plan, monkeypatch)
    web(service, LONG_EN)
    turn = service.turn("alice", "How long does it take to walk to the climbing gym?", "q1", scenario="quick")
    [entry] = [entry for entry in shown(turn) if "climbing gym" in entry["text"]]
    assert entry["text"].endswith(" (cut)") or " (cut) (" in entry["text"]
    assert turn["recall"]["use"].startswith("Entries marked “(cut)”") and f"ids:['{entry['id']}']" in turn["recall"]["use"]


def test_with_nothing_cut_recall_use_is_as_before(service, plan, monkeypatch):
    seeded(service, plan, monkeypatch)
    web(service, "港边虚构咖啡馆厨房 21:00 停止点餐", url="https://example.org/cafe")
    turn = service.turn("alice", "港边咖啡馆今晚几点停止点餐？", "q1", scenario="quick")
    assert shown(turn) and not any("（已截）" in entry["text"] for entry in shown(turn))
    assert turn["recall"]["use"] == module.RECALL_USE["zh"]


@pytest.mark.parametrize("scenario", ["quick", None])
def test_every_cut_entry_is_named_once_in_the_lead_and_each_text_keeps_to_the_limit(service, plan, monkeypatch, scenario):
    seeded(service, plan, monkeypatch)
    for n in range(4):
        web(service, f"第{n}家" + LONG, url=f"https://example.org/climb{n}")
    turn = service.turn("alice", "去攀岩馆要多久？", "q1", **({"scenario": scenario} if scenario else {}))
    cut = [entry for entry in shown(turn) if "（已截）" in entry["text"]]
    assert len(cut) >= 2 and all(len(entry["text"]) <= module.RECALL_TEXT for entry in turn["recall"]["found"])
    named = turn["recall"]["use"].split("ids:", 1)[1].split("]", 1)[0]
    # every cut entry, in the opening lines or in found, and nothing else
    assert sorted(named.strip("[").split(", ")) == sorted(f"'{entry['id']}'" for entry in cut)


@pytest.mark.parametrize("language", ["zh", "en"])
def test_recall_use_no_longer_calls_found_whole(language):
    use = module.RECALL_USE[language]
    assert "几条全文" not in use and "best, in full" not in use  # the old claim that found is whole
    assert str(module.RECALL_TEXT) in use.split("opening_material")[0]


def test_over_the_length_hosts_read_the_lead_and_the_marks_stay_and_a_cut_entry_left_out_is_named(service, plan, monkeypatch):
    """With fit.py (a result over the limit is shortened): recall.use and the texts are never shortened, so the lead
    with the call and the marks stay; an entry fit leaves out of found is named, with the call that fetches it whole."""
    from tripwright import fit

    seeded(service, plan, monkeypatch)
    for n in range(4):
        web(service, f"第{n}家" + LONG, url=f"https://example.org/climb{n}")
    turn = service.turn("alice", "去攀岩馆要多久？", "q1")
    found = turn["recall"]["found"]
    cut = [entry["id"] for entry in found if "（已截）" in entry["text"]]
    assert len(cut) >= 2
    rest = fit.size(dict(turn, recall=dict(turn["recall"], found=[])))
    # over by a little (the copies go), and by enough that found is cut too: fit stops at the first that fits
    for limit in (fit.size(turn) - 400, rest + fit.size(found) // 3):
        out = fit.fit("turn", turn, limit)
        assert fit.size(out) <= limit and out["recall"]["use"] == turn["recall"]["use"], limit
        kept = out["recall"]["found"]
        assert kept == found[:len(kept)]  # whole entries, marks and all, from the top
        left = [entry["id"] for entry in found[len(kept):]]
        notes = [part["how"] for part in out["trimmed"]["parts"] if part["part"] == "recall.found"]
        if left:
            assert len(notes) == 1 and "query(kind='saved', arguments={ids:[" in notes[0]
            assert all(f"'{item}'" in notes[0] for item in left)
        else:
            assert not notes
