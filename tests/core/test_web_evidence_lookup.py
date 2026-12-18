"""Plan checks should read eligible web evidence once and preserve all binding checks."""
from statistics import median
from time import perf_counter

import pytest

from tripwright.checks import check_plan, evidence_status
from tripwright.evidence import snapshot
from tripwright.storage import Store
from tripwright.trip import Trip

AT = "2030-01-01T10:00:00+00:00"
DAY = "2030-01-01"


def itinerary(days=1):
    rows = []
    for i in range(1, days + 1):
        block = dict(id=f"visit{i}", kind="visit", place="hall", start="10:00", end="11:00",
                     critical_facts=["ticket_applicability"])
        track = dict(subject=["p"], blocks=[block])
        rows.append(dict(date=f"2030-01-{i:02}", title="Visit", area="sample",
                         plans=[dict(name="Visit", tracks=[track])]))
    return Trip.model_validate(dict(
        id="sample", title="Visit", timezone="UTC", start=DAY, end=rows[-1]["date"], areas=["sample"],
        people=[dict(id="p", name="Guest")], days=rows,
        places=[dict(id="hall", name="Hall", name_local="Hall", area="sample", kind="museum")],
    )).model_dump(mode="json")


def evidence(plan):
    return dict(id="valid", kind="web", type="opening_hours", date=DAY, place_id="hall",
                facts=["opening_hours"], counts_as_checked=True, quote_found=True, read_from="page",
                binding=snapshot(plan, dict(block_id="visit1", date=DAY)), fetched_at=AT,
                valid_until="2030-01-03T10:00:00+00:00")


def status(store, binding, place="hall", **kwargs):
    return evidence_status(store, "owner", [], day=DAY, place=place, fact="opening_hours",
                           at=AT, binding=binding, **kwargs)


@pytest.mark.parametrize("changes,expected", [
    ({}, True), (dict(valid_until=AT), False), (dict(binding={}), False),
    (dict(quote_found=False), False), (dict(read_from="search_snippet"), False),
    (dict(counts_as_checked=False), False), (dict(type="fare"), False),
    (dict(stale=True), False), (dict(facts=[]), False),
])
def test_direct_and_plan_lookup_agree(changes, expected):
    store = Store()
    plan = itinerary()
    row = evidence(plan)
    store.put("evidence", "owner", row | changes)
    store.put("evidence", "other", row)
    assert status(store, row["binding"]) is expected
    report = check_plan(store, "owner", plan, at=AT)
    check = next(c for c in report["checks"] if c["id"].endswith(":opening_hours"))
    assert check["status"] == ("passed" if expected else "unverified")


def test_null_keys_order_and_exact_lookup_plan():
    store = Store()
    row = evidence(itinerary())
    no_place = dict(row, id="absent", place_id=None)
    no_date = dict(row, id="undated", date=None)
    for record in [row, no_place, no_date, dict(row, id="skip", kind="other")]:
        store.put("evidence", "owner", record)
    assert store.web_evidence("owner") == [row, no_place, no_date]
    assert store.web_evidence("owner", date=None) == [no_date]
    assert store.web_evidence("owner", place_id=None) == [no_place]
    assert status(store, row["binding"], None)
    statements = []
    store.connection.set_trace_callback(statements.append)
    assert status(store, row["binding"], None, web_index={}) is False
    assert not statements
    assert status(store, row["binding"])
    store.connection.set_trace_callback(None)
    query, = statements
    plan = list(store.connection.execute("EXPLAIN QUERY PLAN " + query))
    print(query, plan)
    assert any("SEARCH evidence USING INDEX evidence_web_lookup" in step[-1] for step in plan)


def test_old_read_only_database(tmp_path):
    path = tmp_path / "old.sqlite3"
    plan = itinerary()
    row = evidence(plan)
    writable = Store(path)
    writable.put("evidence", "owner", row)
    report = check_plan(writable, "owner", plan, at=AT)
    writable.connection.execute("DROP INDEX IF EXISTS evidence_web_lookup")
    writable.close()
    original = path.read_bytes()
    store = Store(path, read_only=True)
    assert store.web_evidence("owner") == [row]
    assert status(store, row["binding"])
    assert check_plan(store, "owner", plan, at=AT) == report
    store.close()
    assert path.read_bytes() == original


def test_four_hundred_web_records_one_read_per_plan():
    store = Store()
    plan = itinerary(14)
    row = evidence(plan)
    store.put("evidence", "owner", row)
    for i in range(1, 400):
        store.put("evidence", "owner", dict(row, id=str(i), type="fare" if i % 2 else "opening_hours",
                                           binding=None, quote="Sample page " * 40))
    statements = []
    store.connection.set_trace_callback(statements.append)
    report = check_plan(store, "owner", plan, at=AT)
    store.connection.set_trace_callback(None)
    checks = [c for c in report["checks"] if c["id"].startswith("evidence:")]
    assert len(checks) == 28 and sum(c["status"] == "passed" for c in checks) == 1
    times = []
    for _ in range(9):
        start = perf_counter()
        actual = check_plan(store, "owner", plan, at=AT)
        times.append((perf_counter() - start) * 1000)
        assert actual == report
    reads = [q for q in statements if "FROM evidence " in q]
    print(f"web reads={len(reads)}, median={median(times):.2f} ms, range={min(times):.2f}-{max(times):.2f} ms")
    assert len(reads) == 1
    assert len(list(store.connection.execute(reads[0]))) == 1
