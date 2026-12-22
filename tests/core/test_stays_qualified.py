"""Use the shipped gazetteer to exercise homonyms without embedding routes."""
from tripwright import stays
from tripwright.render import links


def test_qualified_end_beats_a_bare_homonym_on_either_leg():
    table = links.flight_places()
    checked = 0
    for (kind, code), (country, _, _, name) in table["places"].items():
        if kind != "city" or len(table["names"].get(links.folded(name), ())) < 2:
            continue
        qualified = f"{name}, {country}"
        if links.flight_place(qualified) != code:
            continue
        bare = links.flight_place(name)
        if not bare or isinstance(bare, links.Unsure) or bare == code:
            continue
        for first, last in [(qualified, name), (name, f"{name} ({country})"), (f"{name} ({code})", name)]:
            night = dict(place=name, arrive=f"Start → {first} 2030-01-01", leave=f"{last} → End 2030-01-02")
            assert stays.same_place(night, code), night
            assert stays.same_place(night, qualified), night
            assert not stays.same_place(night, bare), night
            assert not stays.same_place(night, name), night
            assert stays.same_place(dict(night, leave=f"{bare} → End 2030-01-02"), bare)
        checked += 1
    assert checked > 0


def test_duplicate_city_names_with_explicit_codes_or_country():
    groups = {}
    for (kind, code), (country, _, _, name) in links.flight_places()["places"].items():
        if kind == "city":
            groups.setdefault(links.folded(name), []).append((name, country, code))
    singletons = (group[0][2] for group in groups.values() if len(group) == 1)
    start, end = next(singletons), next(singletons)
    for group in groups.values():
        if len(group) < 2:
            continue
        for name, country, code in group:
            endpoints = [code, f"{name} ({code})"]
            if sum(cc == country for _, cc, _ in group) == 1:
                endpoints.append(f"{name}, {country}")
            for endpoint in endpoints:
                night, = stays.nights([(start, endpoint, "2030-01-01", "air"),
                                       (endpoint, end, "2030-01-02", "air")])
                assert stays.same_place(night, code), endpoint
                for _, _, other in group:
                    if other != code:
                        assert not stays.same_place(night, other), endpoint


def test_unknown_parenthetical_suffix_cannot_resolve_to_the_first_word():
    table = links.flight_places()
    code, name = next((code, name) for (kind, code), (_, _, _, name) in table["places"].items()
                      if kind == "city" and name.isalpha() and links.flight_place(name) == code)
    for suffix in ("Unknown", "QQQ"):
        label = f"{name} ({suffix})"
        night = dict(place=label, arrive=f"Start → {label} 2030-01-01")
        assert not stays.same_place(night, code)
        assert stays.same_place(night, label)
