import pytest

from tripwright.providers import pages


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
