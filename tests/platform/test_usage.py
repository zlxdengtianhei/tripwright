from tripwright.platform.usage import AI_APP, SIGN_IN, WEB, UsageLog

DAY = 86_400
START = 1_798_000_000.0  # 2026-12-23


class Clock:
    now = START

    def __call__(self):
        return self.now


def test_a_person_counts_once_a_day_and_once_a_month_however_they_come_in():
    clock = Clock()
    log = UsageLog(clock=clock)
    first = log._day()
    for _ in range(3):
        log.note(WEB, "u1")
    log.note(AI_APP, "u1")
    log.note(AI_APP, "u2")
    assert (log.people(first, first, WEB, AI_APP), log.people(first, first, WEB), log.times(first, AI_APP)) == (2, 1, 2)
    clock.now += DAY
    log.note(WEB, "u1")
    assert log.people(first, log._day(), WEB, AI_APP) == 2
    assert "last 30 days: 2 people" in log.report()


def test_only_known_link_names_are_kept():
    log = UsageLog(clock=Clock())
    log.note_visit("share")
    log.note_visit("anything-a-stranger-types")
    log.note_visit(None)
    actions = {row[0] for row in log._conn.execute("SELECT action FROM usage_days")}
    assert actions == {"visit", "visit:share"} and log.times(log._day(), "visit") == 3


def test_joined_accounts_become_one_person():
    log = UsageLog(clock=Clock())
    day = log._day()
    log.note(WEB, "old")
    log.note(WEB, "kept")
    log.reassign("old", "kept")
    assert log.people(day, day, WEB) == 1 and log.times(day, WEB) == 2


def test_old_rows_are_deleted_when_the_site_starts(tmp_path):
    clock = Clock()
    log = UsageLog(tmp_path / "usage.sqlite", clock=clock)
    log.note(SIGN_IN, "u1")
    old = log._day()
    clock.now += 401 * DAY
    assert UsageLog(tmp_path / "usage.sqlite", clock=clock).times(old, SIGN_IN) == 0


def test_old_rows_are_deleted_while_the_site_keeps_running():
    clock = Clock()
    log = UsageLog(clock=clock)
    log.note(SIGN_IN, "u1")
    old = log._day()
    clock.now += 401 * DAY
    log.note(WEB, "u2")
    assert log.times(old, SIGN_IN) == 0


def test_old_rows_are_deleted_also_when_nobody_comes_back():
    clock = Clock()
    log = UsageLog(clock=clock)
    log.note(SIGN_IN, "u1")
    clock.now += 401 * DAY
    log.expire()
    assert log._conn.execute("SELECT count(*) FROM usage_days").fetchone()[0] == 0


def test_a_broken_counter_does_not_break_the_request(capsys):
    log = UsageLog(clock=Clock())
    log._conn.close()
    log.note(WEB, "u1")
    assert "not counted" in capsys.readouterr().err


def test_a_deleted_account_is_not_counted_any_more():
    log = UsageLog(clock=Clock())
    for account in ("usr_a", "usr_b"):
        log.note(WEB, account)
    log.erase("usr_a")
    log.note(WEB, "usr_a")  # a request that was still running
    assert log.people(log._day(), log._day(), WEB) == log.times(log._day(), WEB) == 1
