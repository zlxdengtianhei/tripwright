"""Fare search links (2026-12-12): Skyscanner's documented Affiliates Link formats, Google Flights' and Booking.com's
common formats, each URL compared character by character; one way, a return, an open jaw, a month of prices, a stay."""
import pytest

from tripwright.render import links

SKY = "https://skyscanner.net/g/referrals/v1/flights"


def test_one_way_and_return_use_the_day_view_and_an_open_jaw_the_multicity_page():
    assert links.skyscanner_flights([("LHR", "JFK", "2027-02-10")]) == \
        f"{SKY}/day-view/?origin=lhr&destination=jfk&outboundDate=2027-02-10&adultsv2=1"
    assert links.skyscanner_flights([("LHR", "JFK", "2027-02-10"), ("JFK", "LHR", "2027-02-17")], adults=2, currency="SEK") == \
        f"{SKY}/day-view/?origin=lhr&destination=jfk&outboundDate=2027-02-10&inboundDate=2027-02-17&adultsv2=2&currency=SEK"
    # into New York, home from Boston: an open jaw
    assert links.skyscanner_flights([("LHR", "JFK", "2027-02-10"), ("BOS", "LHR", "2027-02-17")], partner="2850210") == \
        (f"{SKY}/multicity/?origin0=lhr&date0=2027-02-10&destination0=jfk&origin1=bos&date1=2027-02-17&destination1=lhr"
         "&adultsv2=1&mediaPartnerId=2850210")


def test_the_month_view_preselects_the_days_given_and_takes_a_month_alone():
    assert links.skyscanner_month([("LHR", "SFO", "2027-02-03"), ("SFO", "LHR", "2027-03-08")], currency="EUR") == \
        (f"{SKY}/calendar-month-view/?origin=lhr&destination=sfo&oym=2027-02&iym=2027-03&rtn=1&selectedoday=03"
         "&selectediday=08&adultsv2=1&currency=EUR")
    assert links.skyscanner_month([("LON", "SFO", "2027-02")]) == \
        f"{SKY}/calendar-month-view/?origin=lon&destination=sfo&oym=2027-02&rtn=0&adultsv2=1"


def test_google_flights_and_booking_use_their_common_formats():
    assert links.google_flights("LHR", "JFK", "2027-02-10", back="2027-02-17", currency="SEK") == \
        "https://www.google.com/travel/flights?q=Flights%20from%20LHR%20to%20JFK%20on%202027-02-10%20through%202027-02-17&curr=SEK"
    assert links.google_flights("lhr", "jfk", "2027-02-10") == \
        "https://www.google.com/travel/flights?q=Flights%20from%20LHR%20to%20JFK%20on%202027-02-10"
    assert links.booking_stays("L'Haÿ-les-Roses", "2027-02-15", "2027-02-18", adults=2, currency="EUR") == \
        ("https://www.booking.com/searchresults.html?ss=L%27Ha%C3%BF-les-Roses&checkin=2027-02-15&checkout=2027-02-18"
         "&group_adults=2&no_rooms=1&group_children=0&selected_currency=EUR")


def test_search_links_say_which_formats_are_documented_and_an_open_jaw_gets_one_google_link_per_leg():
    rows = links.search_links(legs=[("LHR", "JFK", "2027-02-10"), ("BOS", "LHR", "2027-02-17")], currency="SEK")
    assert [(row["site"], row["view"], row["format"]) for row in rows] == [
        ("skyscanner", "multicity", "documented"), ("google-flights", "day", "observed"), ("google-flights", "day", "observed")]
    assert rows[0]["format_source"] == "https://developers.skyscanner.net/docs/referrals/flights-parameters"
    assert rows[1]["format_source"] is None and "not documented" in rows[1]["note"]
    assert all("not opened on a phone" in row["note"] for row in rows)
    assert rows[2]["url"] == "https://www.google.com/travel/flights?q=Flights%20from%20BOS%20to%20LHR%20on%202027-02-17&curr=SEK"
    month = links.search_links(legs=[("LHR", "SFO", "2027-02")])
    assert [(row["site"], row["view"]) for row in month] == [("skyscanner", "month")]
    both = links.search_links(legs=[("LHR", "JFK", "2027-02-10")], place="Manhattan", checkin="2027-02-10", checkout="2027-02-12")
    assert [(row["site"], row["for"]) for row in both] == [("skyscanner", "flight"), ("skyscanner", "flight"),
                                                          ("google-flights", "flight"), ("booking", "stay"), ("airbnb", "stay")]


@pytest.mark.parametrize("call, message", [
    (lambda: links.skyscanner_flights([("Atlantis", "JFK", "2027-02-10")]), "IATA"),
    (lambda: links.skyscanner_flights([("LHR", "JFK", "10.02.2027")]), "Invalid isoformat"),
    (lambda: links.skyscanner_month([("LHR", "JFK", "2027-02-10"), ("BOS", "LHR", "2027-02-17")]), "open jaw"),
    (lambda: links.skyscanner_flights([("LHR", "JFK", "2027-02-10")] * 7), "1 to 6 legs"),
    (lambda: links.booking_stays("Manhattan", "2027-02-12", "2027-02-12"), "must be after"),
    (lambda: links.search_links(legs=[("LHR", "JFK", "2027-02"), ("BOS", "LHR", "2027-02-17")]), "full date"),
    (lambda: links.search_links(legs=[("LHR", "JFK", "2027-02-10")], currency="kr"), "three-letter"),
    (lambda: links.search_links(place="Manhattan", checkin="2027-02-10"), "place, checkin and checkout"),
    (lambda: links.search_links(), "Give legs"),
])
def test_bad_fare_link_input_is_refused(call, message):
    with pytest.raises(ValueError, match=message):
        call()
