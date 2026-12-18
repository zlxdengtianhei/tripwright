"""A quote joined from a flattened HTML table counts only when it is the page's own words (pr45-review of a0df773,
R3: the table path checked a bag of tokens, so a quote with the time ranges or the weekdays swapped, or with a word
the page does not have, counted as checked). Every word and number of the quote must be in one compact window of
the page, in the page's order, with words left out but no time skipped (a quotation with an ellipsis, never a
reordering). Invented 2027 pages only."""
import pytest

from tripwright.evidence import opening_hours_place_matches
from tripwright.providers.pages import hours_excerpt, quote_on

HALL = "Opening hours Mo - Fr: 9.00 to 22.00; Sa - So: 10.00 to 20.00 Climbing hall and bistro"
COLUMNS = "Our opening times Climbing: Bistro: Warm kitchen: Mo - So: 9.00 to 22.00 Mo - So: 9.00 to 23.00"
CABLEWAY = ("Cableway PeakLine Mon-Fri Sat, Sun + holidays 09:00 - 16:45 09:00 - 16:45 "
            "Our cable cars run every 15 minutes.")
SEASON = ("Jahresübersicht Betriebszeiten Letzte Berg- & Talfahrt Letzte Talfahrt "
          "1. Jänner - 28. Februar 9.00 - 16.00 Uhr 15.30 Uhr 16.00 Uhr")


@pytest.mark.parametrize("quote, page", [
    ("Climbing: Mo - So: 9.00 to 22.00", COLUMNS),
    ("Bistro: Mo - So: 9.00 to 22.00", COLUMNS),  # what a plain substring of a flattened table also says: no worse
    ("PeakLine: Mon–Fri Sat, Sun + holidays: 09:00 - 16:45 09:00 - 16:45", CABLEWAY),
    ("Mo - Fr: 9.00 to 22.00; Sa - So: 10.00 to 20.00", HALL),
    ("Climbing hall: Mo - Fr: 9.00 to 22.00", "Climbing hall Mo - Fr 9.00 to 22.00 Sa - So 10.00 to 20.00"),
])
def test_a_quote_of_the_pages_own_words_joined_across_cells_counts(quote, page):
    assert quote_on(quote, page) is True


@pytest.mark.parametrize("quote, page, why", [
    ("Mo - Fr: 10.00 to 20.00; Sa - So: 9.00 to 22.00", HALL, "time ranges swapped (the judge's probe)"),
    ("Sa - So: 9.00 to 22.00; Mo - Fr: 10.00 to 20.00", HALL, "weekdays swapped, ranges in page order"),
    ("Climbing hall and solarium: Mo - Fr: 9.00 to 22.00; Sa - So: 10.00 to 20.00", HALL, "a word the page does not have"),
    ("Climbing: Solarium: Warm kitchen: Mo - So: 9.00 to 22.00", COLUMNS, "a label the page does not have"),
    ("Mo - Fr: 9.00 to 21.00; Sa - So: 10.00 to 20.00", HALL, "a time changed"),
    ("Mo - Fr: 22.00 to 9.00", HALL, "a range reversed"),
    ("1. Jänner – 28. Februar: 9.00 – 16.00 Uhr; letzte Berg- und Talfahrt 15.30 Uhr", SEASON, "not the page's words"),
    ("Mo - Fr: 10.00 to 20.00", HALL, "a time skipped to join the weekdays to the weekend range"),
    ("PeakLine: Mon–Fri 09:00 - 16:45; Sat, Sun + holidays 09:00 - 16:45", CABLEWAY, "headers moved between the values"),
    ("Climbing: Mo - Fr 09:00 - 22:00; Sa - So 10:00 - 20:00", "Facility Mo - Fr Sa - So Climbing 09:00 - 22:00 10:00 - 20:00",
     "the row label moved before the column headers"),
])
def test_a_quote_that_is_not_the_pages_own_words_does_not_count(quote, page, why):
    assert quote_on(quote, page) is False, why


@pytest.mark.parametrize("quote, page", [
    ("Sundays: 9.00 to 22.00", "Not open on Sundays. Open 9.00 to 22.00"),
    ("Sundays: 9.00 to 22.00", "Sundays: closed. Mon-Sat: 9.00 to 22.00"),
    ("public holidays: 9.00 to 22.00", "Closed Sundays and public holidays. Open Mon-Sat 9.00 to 22.00"),
    ("Sundays: 9.00 to 22.00", "Except Sundays: Open 9.00 to 22.00"),
    ("Mon: 9.00 to 17.00; Wed: closed", "Mon: closed. Tue: 9.00 to 17.00. Wed: closed."),
    ("Sonntags: 9.00 bis 22.00", "Sonntags geschlossen. Mo-Sa: 9.00 bis 22.00"),
    ("Sonntag: 9.00 bis 22.00", "Nicht geöffnet am Sonntag. Mo-Sa: 9.00 bis 22.00"),
    ("Sonntag: 9.00 bis 22.00", "Sonntag Ruhetag. Mo-Sa: 9.00 bis 22.00"),
    ("Sonntag: 9.00 bis 22.00", "außer Sonntag täglich 9.00 bis 22.00"),
    ("Jänner: 9.00 bis 22.00", "Geschlossen am 1. Jänner. Mo-Sa: 9.00 bis 22.00"),
    ("Dimanche: 9.00 à 22.00", "Dimanche fermé. Lun-Sam: 9.00 à 22.00"),
    ("dimanche: 9.00 à 22.00", "sauf dimanche de 9.00 à 22.00"),
    ("Domenica: 9.00-22.00", "Domenica chiuso. Lun-Sab: 9.00-22.00"),
    ("Söndagar: 9.00-22.00", "Söndagar stängt. Mån-Lör: 9.00-22.00"),
    ("周日: 09:00-18:00", "周日 闭馆。周一至周六 09:00-18:00"),
    ("周日: 09:00-18:00", "不开放 周日。周一至周六 09:00-18:00"),
    ("周日: 09:00-18:00", "周日 全天暂停营业。平日 09:00-18:00"),
])
def test_table_quote_cannot_turn_a_closure_into_opening_hours(quote, page):
    assert quote_on(quote, page) is False


@pytest.mark.parametrize("quote, page", [
    ("Climbing: Mo - Sa: 9.00 to 22.00", "Not open on Sundays. Climbing: Bistro: Mo - Sa: 9.00 to 22.00"),
    ("Sundays: closed; Mo - Sa: 9.00 to 22.00", "Sundays: closed. Bistro: Mo - Sa: 9.00 to 22.00"),
    ("大厅: 09:00-18:00", "大厅 休息区 09:00-18:00"),
    ("Sundays: 9.00 to 22.00", "Closed Sundays. Summer Sundays: Open 9.00 to 22.00"),
    ("Bistro: 9.00 to 22.00", "Bistro: North entrance 9.00 to 22.00"),
])
def test_table_quote_keeps_closures_and_respects_clause_boundaries(quote, page):
    assert quote_on(quote, page) is True


def test_a_host_that_misses_copies_the_excerpt_and_then_counts():
    """The way back for a quote that does not count: the receipt's page_excerpt is the page's own text."""
    quote = "1. Jänner – 28. Februar: 9.00 – 16.00 Uhr; letzte Berg- und Talfahrt 15.30 Uhr"
    excerpt = hours_excerpt(SEASON, quote)
    assert excerpt and "9.00 - 16.00" in excerpt
    assert quote_on(excerpt, SEASON) is True


def test_place_text_of_another_city_in_the_plan_is_not_the_target_place():
    """pr45-review R2: the optional `place` on opening_hours named another city of a two-city plan and was taken."""
    plan = dict(areas=["Salzburg", "Graz"], places=[
        dict(id="pl-hall", name="Nordwand Hall", area="Salzburg"),
        dict(id="pl-museum", name="Uhrturm Museum", area="Graz"),
    ])
    assert opening_hours_place_matches("Salzburg", plan, "pl-hall") is True
    assert opening_hours_place_matches("Nordwand Hall", plan, "pl-hall") is True
    assert opening_hours_place_matches("Graz", plan, "pl-hall") is False
