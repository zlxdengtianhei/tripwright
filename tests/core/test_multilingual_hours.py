import asyncio

import httpx
import pytest

from tripwright.providers import pages
from tripwright.service import Tripwright
from tripwright.storage import Store


def test_clock_full_stop_separates_an_exception_from_a_later_valid_occurrence():
    hours = "Sundays: 09:00-17:00"
    winter = f"Winter: Except {hours}"
    page = f"{winter}. Summer: {hours}"
    assert not pages.quote_on(hours, winter)
    assert pages.quote_on(f"Summer: {hours}", page)
    assert pages.quote_on(hours, page)
    assert not pages.quote_on("Sonntag 9.00-17.00", "Except 1. Sonntag 9.00-17.00")
    assert pages._extract_weekdays("1. Sonntag geschlossen. Mo-Sa: 09:00-17:00") == (set(range(6)), {6})


@pytest.mark.parametrize("closed", [
    "Fermé le dimanche", "Fermé les dimanches", "Dimanche fermé",
    "Chiuso la domenica", "Domenica: chiuso", "Stängt på söndag", "Söndag: stängt",
    "Söndagar stängt", "Cerrado el domingo", "Domingo: cerrado", "Gesloten op zondag",
    "Zondag: gesloten", "周日闭馆", "闭馆：周日", "星期天不开放", "礼拜日休馆",
])
def test_local_closure_overrides_daily_hours(closed):
    text = "Open daily 09:00-17:00. " + closed
    assert pages._extract_weekdays(closed) == (set(), {6})
    assert not pages.valid_hours_segments(text, "2027-02-14")
    assert not pages.can_adopt_hours_excerpt("Sunday 09:00-17:00", text)[0]
    assert not pages.can_adopt_hours_excerpt("09:00-17:00", text, target_date="2027-02-14")[0]
    assert pages.valid_hours_segments(text, "2027-02-15")
    assert pages.can_adopt_hours_excerpt("Monday 09:00-17:00", text, target_date="2027-02-15")[0]


@pytest.mark.parametrize("span", [
    "lundi au samedi", "lun-sam", "måndag till lördag", "lunedì a sabato", "lunes al sábado",
    "maandag tot zaterdag", "周一至周六", "周一到周六", "周一-周六", "星期一至星期六", "周一至六",
])
def test_ranges(span):
    assert pages._extract_weekdays(span) == (set(range(6)), set())


@pytest.mark.parametrize("daily", [
    "每天", "每日", "tous les jours", "tutti i giorni", "dagligen", "todos los días", "dagelijks",
])
def test_daily(daily):
    assert pages._extract_weekdays(daily) == (set(range(7)), set())


def test_closures_stop_at_punctuation_and_ranges_need_separators():
    assert pages._extract_weekdays("Closed Sundays. Monday 09:00-17:00") == ({0}, {6})
    assert pages._extract_weekdays("每逢周一休馆。星期二开放") == ({1}, {0})
    assert pages._extract_weekdays("周一至六开放，周日闭馆") == (set(range(6)), {6})
    assert pages._extract_weekdays("周五至周日休馆") == (set(), {4, 5, 6})
    assert pages._extract_weekdays("Sunday, a Tuesday") == ({6, 1}, set())
    assert pages._extract_weekdays("mar dim man son lor ma wo vr za zo lundiAsamedi") == (set(), set())


def test_ascii_three_letter_abbreviations_only_match_explicit_ranges():
    assert pages._extract_weekdays("lun-sam 09:00-18:00") == (set(range(6)), set())
    assert pages._extract_weekdays("mer-dom 10:00-17:00") == ({2, 3, 4, 5, 6}, set())
    for word in ("mer", "dom", "tor", "ons", "vie", "lun", "sam"):
        assert pages._extract_weekdays(word) == (set(), set())


@pytest.mark.parametrize("word, day", [
    ("lundi", 0), ("mardi", 1), ("mercredi", 2), ("jeudi", 3), ("vendredi", 4), ("samedi", 5), ("dimanche", 6),
    ("måndag", 0), ("tisdag", 1), ("onsdag", 2), ("torsdag", 3), ("fredag", 4), ("lördag", 5), ("söndag", 6),
    ("lunes", 0), ("martes", 1), ("miércoles", 2), ("jueves", 3), ("viernes", 4), ("sábado", 5), ("domingo", 6),
    ("maandag", 0), ("dinsdag", 1), ("woensdag", 2), ("donderdag", 3), ("vrijdag", 4), ("zaterdag", 5), ("zondag", 6),
    ("mån", 0), ("mié", 2), ("lör", 5), ("sáb", 5), ("sön", 6),
])
def test_full_weekday_names_and_accented_abbreviations_still_match_standalone(word, day):
    assert pages._extract_weekdays(word) == ({day}, set())


B2_SAMPLES = [
    ("Dom zu Salzburg", "Dom zu Salzburg: Täglich geöffnet 09:00 - 17:00 Uhr", "Täglich geöffnet 09:00 - 17:00 Uhr",
     "2027-04-11", (set(range(7)), set())),
    ("Montenvers - Mer de Glace", "Train du Montenvers - Mer de Glace: Open 09:00 - 16:30", "Open 09:00 - 16:30",
     "2027-04-10", (set(), set())),
    ("Salzburger Dom", "Salzburger Dom — Öffnungszeiten: 09:00 - 17:00 Uhr", "Öffnungszeiten: 09:00 - 17:00 Uhr",
     "2027-04-06", (set(), set())),
    ("Brandenburger Tor", "Brandenburger Tor Info: Geöffnet 09:00 - 18:00 Uhr", "Geöffnet 09:00 - 18:00 Uhr",
     "2027-04-06", (set(), set())),
    ("audio add-ons", "Opening hours: 09:00 - 17:00 (audio add-ons at desk)", "Opening hours: 09:00 - 17:00",
     "2027-04-06", (set(), set())),
    ("Musée de la vie romantique", "Musée de la vie romantique — Horaires: Open 10:00 - 18:00", "Open 10:00 - 18:00",
     "2027-04-10", (set(), set())),
]


def test_real_venue_and_prose_pages_stay_sourced_through_web_evidence():
    html_map = {f"https://v{i}.example/h": f"<html><body><p>{sample[1]}</p></body></html>"
                for i, sample in enumerate(B2_SAMPLES)}

    async def handle(request):
        return httpx.Response(200, text=html_map[str(request.url)], headers={"content-type": "text/html; charset=utf-8"})

    store = Store()
    service = Tripwright(store)
    client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    service.query_router.pages = pages.PageReader(client=client, check_address=False)
    try:
        for i, (label, text, excerpt, date, expected_days) in enumerate(B2_SAMPLES):
            assert pages._extract_weekdays(text) == expected_days, label
            result = asyncio.run(service.query("owner", "web_evidence", dict(
                type="opening_hours", url=f"https://v{i}.example/h", claim=excerpt, quote=excerpt, date=date,
            )))
            assert result["status"] == "sourced", (label, result)
            assert result["counts_as_checked"] is True, label
    finally:
        asyncio.run(client.aclose())
        service.jobs.stop()
        store.close()
