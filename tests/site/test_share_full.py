"""A share page in full, the default (the user, 2026-12-12: privacy is not the main burden; addresses must be exact):
the plan as the private repository has it, and a scan that stops only what someone holding the page could use
directly (`privacy.PUBLIC_BLOCKS`). All people, places and numbers are invented; keys are built at run time from
repeated characters, so no string here looks like a real secret to a scanner."""
from __future__ import annotations

import pytest

from test_share import PEOPLE, NOW, block, sample_plan, site_text, with_text
from tripwright.site import privacy
from tripwright.site.share import ShareBlocked, share_site


def build(tmp_path, plan=None, **options):
    return share_site(plan or sample_plan(), tmp_path / "site", people=PEOPLE, now=NOW, **options)


def test_the_page_shows_people_the_stay_its_address_and_flights_as_the_plan_has_them(tmp_path):
    plan = sample_plan()
    plan["days"][0]["plans"][0]["tracks"][0]["blocks"][0] = block(
        "b1", "09:30", "10:00", "travel", text="住处 → 美术馆", line="U6", walk_minutes=4)
    result = build(tmp_path, plan)
    text = site_text(result["out"])
    day = (result["out"] / "2030-07-14.html").read_text()
    for shown in ("Fiona Example", "Kasimir Beispiel", "Hotel Fictiva Rosengarten", "Musterweg 17", "QX 4821", "QX4821 起飞"):
        assert shown in text, shown
    assert "Hotel Fictiva Rosengarten, Musterweg 17, 1070 Wien" in day
    # the stay has coordinates, so its map link uses coordinates (while its full address stays printed above);
    # places without coordinates still fall back to searching by local name
    assert "query=48.201234,16.351234" in day
    assert "query=Kunsthalle%20Beispiel%2C%20Museumsplatz%201%2C%201070%20Wien" in day
    assert "步行 4 分钟" in day or "4 min walk" in day
    for code in ("Traveler A", "旅伴 A", "a hotel in 1070 Wien"):
        assert code not in text, code
    assert "内容照计划原样公开" in day and "人名用代号" not in day
    assert result["swapped"] == {}
    # a booking's own reference and confirmation number are never on the page: bookings are not read into it
    assert "ZX93KD7" not in text and "5550123987" not in text


def test_redact_keeps_the_older_rewrites(tmp_path):
    text = site_text(build(tmp_path, redact=True)["out"])
    assert "Fiona Example" not in text and "Traveler A" in text and "a hotel in 1070 Wien" in text and "人名用代号" in text


@pytest.mark.parametrize("legal", ["打 +43 660 1234567 联系", "前台 +43 1 555 0123", "请写信到 fiction.person@example.test",
                                   "改坐 LH 1234", "13812345678", "1234567890123", "Musterweg 17, 1070 Wien", "4 人", "€13.40",
                                   "Secret: 屋顶酒吧", "valid card 123456"])
def test_what_the_user_chose_to_share_passes(tmp_path, legal):
    assert legal in (build(tmp_path, with_text(f"照写 {legal} 照写"))["out"] / "2030-07-14.html").read_text()


def card() -> str:
    return "4111 1111 1111 1111"  # the test number of the card networks; passes the Luhn check


@pytest.mark.parametrize("private, category", [
    (lambda: "API key: " + "k1" * 12, "credential"),
    (lambda: "s" + "k-" + "a" * 40, "credential"),
    (lambda: "gh" + "p_" + "b" * 36, "credential"),
    (lambda: "Wi-Fi 密码：" + "abc12345", "credential"),
    (lambda: "门禁码 4821#", "door code"),
    (lambda: "door code: 1234", "door code"),
    (lambda: "Our door code is 4829", "door code"),
    (lambda: "Door code BLUE", "door code"),  # letters only; the looser reading for a model must not reach this page
    (lambda: "门禁码 ABCD", "door code"),
    (lambda: "The door code is BLUE", "door code"),
    (lambda: "门禁码是 ABCD", "door code"),
    (lambda: "付款卡 " + card(), "bank card"),
    (lambda: "卡号 " + card().replace(" ", ""), "bank card"),
    (lambda: "护照号 E12345678", "identity document"),
    (lambda: "Passport No: X1234567", "identity document"),
    (lambda: "身份证 11010519491231002X", "identity document"),
    (lambda: "订单号 FX20300714A", "booking reference"),
    (lambda: "PNR: QWERTY1", "booking reference"),
    (lambda: "Booking number: ZQ81AB772", "booking reference"),
    (lambda: "取票码 E2027123456", "booking reference"),
    (lambda: "参考 ZX93KD7 改签", "booking reference"),  # the flight booking's own reference field
])
def test_credentials_cards_identity_numbers_and_booking_references_block(tmp_path, private, category):
    first = build(tmp_path)
    before = {path.name: path.read_bytes() for path in first["out"].iterdir()}
    words = private()
    with pytest.raises(ShareBlocked) as caught:
        build(tmp_path, with_text(words))
    assert category in caught.value.findings and caught.value.findings[category] == ["2030-07-14.html"]
    assert set(caught.value.findings) <= set(privacy.PUBLIC_BLOCKS)
    for word in words.split():
        if len(word) >= 6 and any(character.isdigit() for character in word):
            assert word not in str(caught.value)
    assert {path.name: path.read_bytes() for path in first["out"].iterdir()} == before


def test_the_list_of_blocked_categories_is_changed_in_one_place(tmp_path, monkeypatch):
    monkeypatch.setattr(privacy, "PUBLIC_BLOCKS", (*privacy.PUBLIC_BLOCKS, "phone number"))
    with pytest.raises(ShareBlocked) as caught:
        build(tmp_path, with_text("打 +43 660 1234567 联系"))
    assert list(caught.value.findings) == ["phone number"]


def test_a_word_of_the_users_own_list_still_blocks(tmp_path):
    with pytest.raises(ShareBlocked) as caught:
        build(tmp_path, with_text("Geheimwort"), privacy_policy=privacy.Policy(["Geheimwort"]))
    assert list(caught.value.findings) == ["private word"]
