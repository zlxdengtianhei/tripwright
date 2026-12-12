"""Fare search links (2026-12-12): Skyscanner's documented Affiliates Link formats, Google Flights' and Booking.com's
common formats, each URL compared character by character; one way, a return, an open jaw, a month of prices, a stay."""
import pytest

from tripwright.render import links

SKY = "https://skyscanner.net/g/referrals/v1/flights"


def test_one_way_and_return_use_the_day_view_and_an_open_jaw_the_multicity_page():
    assert links.skyscanner_flights([("ARN", "TRN", "2026-12-13")]) == \
        f"{SKY}/day-view/?origin=arn&destination=trn&outboundDate=2026-12-13&adultsv2=1"
    assert links.skyscanner_flights([("ARN", "TRN", "2026-12-13"), ("TRN", "ARN", "2026-12-22")], adults=2, currency="SEK") == \
        f"{SKY}/day-view/?origin=arn&destination=trn&outboundDate=2026-12-13&inboundDate=2026-12-22&adultsv2=2&currency=SEK"
    # into Turin, home from Milan: an open jaw
    assert links.skyscanner_flights([("ARN", "TRN", "2026-12-13"), ("MXP", "ARN", "2026-12-22")], partner="2850210") == \
        (f"{SKY}/multicity/?origin0=arn&date0=2026-12-13&destination0=trn&origin1=mxp&date1=2026-12-22&destination1=arn"
         "&adultsv2=1&mediaPartnerId=2850210")


def test_the_month_view_preselects_the_days_given_and_takes_a_month_alone():
    assert links.skyscanner_month([("ARN", "GNB", "2026-12-05"), ("GNB", "ARN", "2027-01-07")], currency="EUR") == \
        (f"{SKY}/calendar-month-view/?origin=arn&destination=gnb&oym=2026-12&iym=2027-01&rtn=1&selectedoday=05"
         "&selectediday=07&adultsv2=1&currency=EUR")
    assert links.skyscanner_month([("STO", "GNB", "2026-12")]) == \
        f"{SKY}/calendar-month-view/?origin=sto&destination=gnb&oym=2026-12&rtn=0&adultsv2=1"


def test_google_flights_and_booking_use_their_common_formats():
    assert links.google_flights("ARN", "TRN", "2026-12-13", back="2026-12-22", currency="SEK") == \
        "https://www.google.com/travel/flights?q=Flights%20from%20ARN%20to%20TRN%20on%202026-12-13%20through%202026-12-22&curr=SEK"
    assert links.google_flights("arn", "trn", "2026-12-13") == \
        "https://www.google.com/travel/flights?q=Flights%20from%20ARN%20to%20TRN%20on%202026-12-13"
    assert links.booking_stays("Saint-Martin-d'Hères", "2026-12-21", "2026-12-23", adults=2, currency="EUR") == \
        ("https://www.booking.com/searchresults.html?ss=Saint-Martin-d%27H%C3%A8res&checkin=2026-12-21&checkout=2026-12-23"
         "&group_adults=2&no_rooms=1&group_children=0&selected_currency=EUR")


def test_search_links_say_which_formats_are_documented_and_an_open_jaw_gets_one_google_link_per_leg():
    rows = links.search_links(legs=[("ARN", "TRN", "2026-12-13"), ("MXP", "ARN", "2026-12-22")], currency="SEK")
    assert [(row["site"], row["view"], row["format"]) for row in rows] == [
        ("skyscanner", "multicity", "documented"), ("google-flights", "day", "observed"), ("google-flights", "day", "observed")]
    assert rows[0]["format_source"] == "https://developers.skyscanner.net/docs/referrals/flights-parameters"
    assert rows[1]["format_source"] is None and "not documented" in rows[1]["note"]
    assert all("not opened on a phone" in row["note"] for row in rows)
    assert rows[2]["url"] == "https://www.google.com/travel/flights?q=Flights%20from%20MXP%20to%20ARN%20on%202026-12-22&curr=SEK"
    month = links.search_links(legs=[("ARN", "GNB", "2026-12")])
    assert [(row["site"], row["view"]) for row in month] == [("skyscanner", "month")]
    both = links.search_links(legs=[("ARN", "TRN", "2026-12-13")], place="Torino", checkin="2026-12-13", checkout="2026-12-15")
    assert [(row["site"], row["for"]) for row in both] == [("skyscanner", "flight"), ("skyscanner", "flight"),
                                                          ("google-flights", "flight"), ("booking", "stay")]


@pytest.mark.parametrize("call, message", [
    (lambda: links.skyscanner_flights([("Stockholm", "TRN", "2026-12-13")]), "IATA"),
    (lambda: links.skyscanner_flights([("ARN", "TRN", "13.12.2026")]), "Invalid isoformat"),
    (lambda: links.skyscanner_month([("ARN", "TRN", "2026-12-13"), ("MXP", "ARN", "2026-12-22")]), "open jaw"),
    (lambda: links.skyscanner_flights([("ARN", "TRN", "2026-12-13")] * 7), "1 to 6 legs"),
    (lambda: links.booking_stays("Torino", "2026-12-15", "2026-12-15"), "must be after"),
    (lambda: links.search_links(legs=[("ARN", "TRN", "2026-12"), ("MXP", "ARN", "2026-12-22")]), "full date"),
    (lambda: links.search_links(legs=[("ARN", "TRN", "2026-12-13")], currency="kr"), "three-letter"),
    (lambda: links.search_links(place="Torino", checkin="2026-12-13"), "place, checkin and checkout"),
    (lambda: links.search_links(), "Give legs"),
])
def test_bad_fare_link_input_is_refused(call, message):
    with pytest.raises(ValueError, match=message):
        call()
