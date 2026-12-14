"""Bus, train and hostel search links (2026-12-12, second batch): Omio's documented link, FlixBus's, Airbnb's and
Hostelworld's common formats, each URL compared character by character; the city table (ground_cities.yaml) reads a
city however it is written and refuses one it has no ID for. Invented trips only (Paris, Vienna, London, 2027)."""
import pytest

from tripwright.render import links

OMIO = "https://www.omio.com/links/626fa8a9-f982-43d0-ace9-9a13f6b14612"
PARIS, VIENNA = "40de8964-8646-11e6-9066-549f350fcb0c", "40de1f31-8646-11e6-9066-549f350fcb0c"


def test_omio_searches_by_its_own_city_names_and_flixbus_by_city_ids():
    assert links.omio_trip("London", "paris", "2027-03-15") == \
        f"{OMIO}?departurePosTerm=London&arrivalPosTerm=Paris&departureDate=2027-03-15"
    assert links.omio_trip("Frankfurt", "Köln", "2027-04-02", currency="EUR") == \
        f"{OMIO}?departurePosTerm=Frankfurt%20am%20Main&arrivalPosTerm=Cologne&departureDate=2027-04-02&currency=EUR"
    assert links.flixbus_trip("Paris", "Vienna", "2027-03-15", adults=2) == \
        (f"https://shop.global.flixbus.com/search?departureCity={PARIS}&arrivalCity={VIENNA}&rideDate=15.03.2027&adult=2")


@pytest.mark.parametrize("written", ["Vienna", "vienna", "Wien", "WIEN", "维也纳", " Vienna "])
def test_a_city_is_read_whatever_its_spelling(written):
    assert links.ground_city(written)["key"] == "vienna"


def test_accents_spaces_and_hyphens_do_not_matter():
    assert links.ground_city("Zurich")["key"] == links.ground_city("Zürich")["key"] == "zurich"
    assert links.ground_city("frankfurt-am-main")["key"] == "frankfurt"


def test_a_city_without_an_id_is_refused_with_the_cities_known():
    with pytest.raises(ValueError, match="No bus and train search city for 'Atlantis'") as refused:
        links.flixbus_trip("Atlantis", "Paris", "2027-03-15")
    assert "london" in str(refused.value) and "vienna" in str(refused.value)
    with pytest.raises(ValueError):
        links.omio_trip("Paris", "", "2027-03-15")


def test_stays_on_airbnb_and_on_hostelworld_where_the_city_has_an_id():
    assert links.airbnb_stays("Paris", "2027-04-10", "2027-04-12") == \
        "https://www.airbnb.com/s/Paris/homes?checkin=2027-04-10&checkout=2027-04-12&adults=1"
    assert links.airbnb_stays("Le Marais, Paris", "2027-04-10", "2027-04-12", adults=2) == \
        "https://www.airbnb.com/s/Le%20Marais%2C%20Paris/homes?checkin=2027-04-10&checkout=2027-04-12&adults=2"
    assert links.hostelworld_stays("Wien", "2027-03-15", "2027-03-18", adults=2) == \
        "https://www.hostelworld.com/pwa/s?type=city&id=38&from=2027-03-15&to=2027-03-18&guests=2"
    assert links.hostelworld_stays("Manhattan", "2027-03-15", "2027-03-18") is None  # no ID: no link (a 404 without one)
    with pytest.raises(ValueError, match="after checkin"):
        links.airbnb_stays("Paris", "2027-04-12", "2027-04-10")


def test_hotels_on_vio_where_the_city_has_a_place_id():
    # 2026-12-12: opened with these invented stays, "Paris / Mar 15 / Mar 18 / 2 adults" and "Vienna / Apr 10 / Apr 12 / 3 guests"
    assert links.vio_stays("Paris", "2027-03-15", "2027-03-18", adults=2) == \
        "https://www.vio.com/Hotel/Search?placeId=43958&checkIn=2027-03-15&checkOut=2027-03-18&rooms=2"
    assert links.vio_stays("维也纳", "2027-04-10", "2027-04-12", adults=3, rooms=2, currency="EUR") == \
        ("https://www.vio.com/Hotel/Search?placeId=25007&checkIn=2027-04-10&checkOut=2027-04-12&rooms=2%7C1"
         "&curr=EUR&forceCurrencyChange=1")
    assert links.vio_stays("Manhattan", "2027-03-15", "2027-03-18") is None  # no place ID: no link (an empty page with a wrong one)
    assert [links.vio_rooms(adults, rooms) for adults, rooms in ((1, 1), (4, 2), (5, 3))] == ["1", "2|2", "2|2|1"]
    with pytest.raises(ValueError, match="at least 2 adults"):
        links.vio_rooms(1, 2)
    # more rooms than adults: the other sites still get their links, Vio none
    rows = links.search_links(place="Paris", checkin="2027-03-15", checkout="2027-03-18", adults=1, rooms=2)
    assert "vio" not in [row["site"] for row in rows] and rows
    [vio] = [row for row in links.search_links(place="Paris", checkin="2027-03-15", checkout="2027-03-18") if row["site"] == "vio"]
    assert (vio["format"], vio["format_source"], vio["for"]) == ("documented", links.VIO_DOCS, "stay") and "per night" in vio["note"]


def test_search_links_gives_one_search_per_ground_leg_beside_the_flights():
    rows = links.search_links(legs=[("LHR", "CDG", "2027-03-14")], ground=[("Paris", "Vienna", "2027-03-15"),
                                                                          ("Vienna", "Munich", "2027-03-18")])
    assert [(row["site"], row["for"]) for row in rows] == [
        ("skyscanner", "flight"), ("skyscanner", "flight"), ("google-flights", "flight"),
        ("omio", "ground"), ("flixbus", "ground"), ("omio", "ground"), ("flixbus", "ground")]
    omio = rows[3]
    assert omio["format"] == "documented" and omio["format_source"] == links.OMIO_DOCS
    with pytest.raises(ValueError, match="full date"):
        links.search_links(ground=[("Paris", "Vienna", "2027-03")])


def test_every_city_in_the_table_has_names_an_omio_name_a_flixbus_id_and_sources():
    cities = links.ground_cities()
    assert len(cities) >= 500
    with_flixbus = 0
    seen_flixbus: set[str] = set()
    for key, city in cities.items():
        assert len(city.get("country", "")) == 2 and city["country"].isupper()
        assert city["names"] and city["omio"]["name"] and city["omio"]["source"].startswith("https://api.omio.com/")
        if "flixbus" in city:
            with_flixbus += 1
            fb_id = city["flixbus"]["id"]
            assert len(fb_id) == 36 and city["flixbus"]["source"].startswith("https://global.api.flixbus.com/")
            assert fb_id not in seen_flixbus, f"duplicate FlixBus ID {fb_id} on {key}"
            seen_flixbus.add(fb_id)
        for station in city.get("stations") or ():
            assert station["name"] and station["source"].startswith("https://api.omio.com/")
        if "hostelworld" in city:
            assert isinstance(city["hostelworld"]["id"], int) and city["hostelworld"]["source"].startswith("https://www.hostelworld.com/")
        if "vio" in city:
            assert isinstance(city["vio"]["id"], int) and city["vio"]["source"] == f"https://www.vio.com/p/{city['vio']['id']}/en/" + \
                city["vio"]["source"].split("/en/", 1)[1]
    assert with_flixbus >= 400
    # no two cities answer to the same written city or station name
    written = [name for key, city in cities.items()
               for name in {links.folded(name) for name in (key, *city["names"], *(s["name"] for s in city.get("stations") or ()))}]
    assert len(written) == len(set(written))


@pytest.mark.parametrize("station, city", [("Roma Termini", "rome"), ("Wien Hbf", "vienna"),
                                           ("Wien Hauptbahnhof", "vienna"), ("Berlin Hbf", "berlin"),
                                           ("Paris Gare de Lyon", "paris"), ("Venezia Santa Lucia", "venice"),
                                           ("London St Pancras", "london"), ("London Victoria Coach Station", "london"),
                                           ("Firenze SMN", "florence"), ("Barcelona Sants", "barcelona"),
                                           ("Palermo Centrale", "palermo"), ("Sevilla Santa Justa", "seville"),
                                           ("Lisboa Santa Apolónia", "lisbon"), ("Porto Campanhã", "porto"),
                                           ("Basel SBB", "basel"), ("Hamburg Hbf", "hamburg"),
                                           ("Galway", "galway")])
def test_a_station_named_by_its_city_first_is_that_city(station, city):
    """Omio-sourced rail stations resolve verbatim across all cities; legacy first-word fallback stays on main's
    original 34 seed cities verbatim (neither wider nor narrower than main)."""
    assert links.ground_city(station)["key"] == city


def test_a_station_of_a_city_without_an_id_is_still_refused():
    with pytest.raises(ValueError, match="No bus and train search city for 'Mittenwald Bahnhof'"):
        links.ground_city("Mittenwald Bahnhof")
    assert links.flixbus_trip("Galway", "Dublin", "2027-03-15") is None
    assert "departurePosTerm=Galway" in links.omio_trip("Galway", "Dublin", "2027-03-15")
