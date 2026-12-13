"""A turn pushes each literal match to its first RECALL_TEXT characters (service._recall). In the precision measurements
of 2026-12-12, an entry the user's question needed was cut that way: its text ended with "…" while recall.use called
found "in full", and two hosts (Haiku and Sonnet) answered that the repository held no travel time, although the whole
entry had it. A cut entry now ends with a mark, recall.use opens with the call that fetches the cut ones whole, and no
entry is dropped or shortened further (a recall kept wide, measured as worth its precision). Measured next, one host
(Claude Haiku) mostly answered from the marked text without fetching, so the best two long entries now come whole.

The trip, places and texts here are made up."""
import asyncio
import time

import pytest

from tripwright import recall
from tripwright import service as module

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


def test_the_best_two_long_hits_come_whole_within_the_budget_and_the_rest_are_cut():
    def hit(n, size):
        return dict(found="web", id=f"e{n}", text="…" + "窗" * min(size, 238))  # a ranked hit carries a window

    wholes = {("web", f"e{n}"): f"第{n}条" + "全" * size for n, size in enumerate((500, 30, 600, 400))}
    hits = [hit(0, 500), dict(found="web", id="e1", text="第1条" + "全" * 30), hit(2, 600), hit(3, 400)]
    texts = recall.pushed_hits(hits, wholes, limit=140, whole=2, budget=3000, language="zh")
    assert [cut for _, cut in texts] == [False, False, False, True]
    assert texts[0][0] == wholes[("web", "e0")] and texts[2][0] == wholes[("web", "e2")]  # whole from the entry, not the window
    assert texts[1][0] == wholes[("web", "e1")]  # short: whole, and not counted among the two
    assert texts[3][0].endswith("…（已截）") and len(texts[3][0]) == 140
    # what does not fit stays cut, and a later one that fits still comes whole
    texts = recall.pushed_hits(hits, wholes, limit=140, whole=2, budget=1000, language="zh")
    assert [cut for _, cut in texts] == [False, False, True, False]
    # an entry the pool does not hold falls back to the hit's own text
    assert recall.pushed_hits([dict(found="web", id="x", text="短")], {}, limit=140, whole=2, budget=3000) == [("短", False)]


def three(service, claim=LONG):
    for n in range(3):
        web(service, f"第{n}家" + claim, url=f"https://example.org/climb{n}")


def test_the_best_two_come_whole_and_a_third_says_it_is_cut_with_the_call_that_fetches_it(service, plan, monkeypatch):
    seeded(service, plan, monkeypatch)
    three(service)
    turn = service.turn("alice", "去攀岩馆要多久？", "q1", scenario="quick")
    entries = [entry for entry in shown(turn) if "攀岩馆" in entry["text"]]
    whole = [entry for entry in entries if "12 分钟" in entry["text"] and "（已截）" not in entry["text"]]
    [cut] = [entry for entry in entries if "（已截）" in entry["text"]]
    assert len(whole) == module.RECALL_WHOLE and "12 分钟" not in cut["text"]
    use = turn["recall"]["use"]
    lead = module.RECALL_CUT["zh"].format(ids=f"['{cut['id']}']")
    assert use.startswith(lead) and use[len(lead):] == module.RECALL_USE["zh"]
    assert "cut" not in turn["recall"]  # the ids reach the host in the lead only
    # the call in the lead, filled in as it stands, brings the whole text back
    [value] = asyncio.run(service.query("alice", "saved", dict(ids=[cut["id"]])))["evidence"]["value"]
    assert "12 分钟" in value["claim"]


def test_one_long_entry_comes_whole_and_nothing_is_said_about_cutting(service, plan, monkeypatch):
    seeded(service, plan, monkeypatch)
    web(service, LONG)
    turn = service.turn("alice", "去攀岩馆要多久？", "q1", scenario="quick")
    [entry] = [entry for entry in shown(turn) if "攀岩馆" in entry["text"]]
    assert "12 分钟" in entry["text"] and "（已截）" not in entry["text"]
    assert turn["recall"]["use"] == module.RECALL_USE["zh"]


def test_in_english_the_mark_and_the_lead_are_english(service, plan, monkeypatch):
    seeded(service, plan, monkeypatch)
    three(service, LONG_EN)
    turn = service.turn("alice", "How long does it take to walk to the climbing gym?", "q1", scenario="quick")
    [entry] = [entry for entry in shown(turn) if "climbing gym" in entry["text"] and "(cut)" in entry["text"]]
    assert entry["text"].endswith(" (cut)") or " (cut) (" in entry["text"]
    assert turn["recall"]["use"].startswith("Entries marked “(cut)”") and f"ids:['{entry['id']}']" in turn["recall"]["use"]


def test_with_nothing_cut_recall_use_is_as_before(service, plan, monkeypatch):
    seeded(service, plan, monkeypatch)
    web(service, "港边虚构咖啡馆厨房 21:00 停止点餐", url="https://example.org/cafe")
    turn = service.turn("alice", "港边咖啡馆今晚几点停止点餐？", "q1", scenario="quick")
    assert shown(turn) and not any("（已截）" in entry["text"] for entry in shown(turn))
    assert turn["recall"]["use"] == module.RECALL_USE["zh"]


@pytest.mark.parametrize("scenario", ["quick", None])
def test_every_cut_entry_is_named_once_in_the_lead_and_the_texts_keep_to_their_limits(service, plan, monkeypatch, scenario):
    seeded(service, plan, monkeypatch)
    for n in range(5):
        web(service, f"第{n}家" + LONG, url=f"https://example.org/climb{n}")
    turn = service.turn("alice", "去攀岩馆要多久？", "q1", **({"scenario": scenario} if scenario else {}))
    entries = shown(turn)
    cut = [entry for entry in entries if "（已截）" in entry["text"]]
    whole = [entry for entry in entries if "12 分钟" in entry["text"]]
    assert len(cut) >= 2 and len(whole) == module.RECALL_WHOLE
    assert all(len(entry["text"]) <= module.RECALL_TEXT for entry in turn["recall"]["found"] if entry in cut)
    assert sum(len(entry["text"]) for entry in turn["recall"]["found"] if entry in whole) <= module.RECALL_WHOLE_TEXT
    named = turn["recall"]["use"].split("ids:", 1)[1].split("]", 1)[0]
    # every cut entry, in the opening lines or in found, and nothing else
    assert sorted(named.strip("[").split(", ")) == sorted(f"'{entry['id']}'" for entry in cut)


@pytest.mark.parametrize("language", ["zh", "en"])
def test_recall_use_no_longer_calls_found_whole(language):
    use = module.RECALL_USE[language]
    assert "几条全文" not in use and "best, in full" not in use  # the old claim that found is whole
    first = use.split("opening_material")[0]
    assert str(module.RECALL_TEXT) in first and str(module.RECALL_WHOLE) in first
