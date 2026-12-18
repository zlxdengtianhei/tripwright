"""Host-supplied extra_links in share.yaml: top-nav and home-page rendering, href allowlist and skip receipts,
privacy blocking (default and redact: true), and byte-for-byte identity when extra_links is absent.

All trips, people, places, URLs and tokens here are invented (2027 fictional trip); test secrets are assembled at
runtime so static secret scanners stay at zero findings.
"""
from __future__ import annotations

import hashlib
import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

from tripwright.cli import main
from tripwright.repo import layout
from tripwright.repo.notices import open_notices
from tripwright.service import Tripwright
from tripwright.site import Policy
from tripwright.site.publish import connect, connection_file, publish, republish, write_json
from tripwright.site.share import Rules, ShareBlocked, render_pages, share_site
from tripwright.storage import Store

NOW = datetime(2027, 5, 1, 9, 0, tzinfo=timezone.utc)
GIT = ["git", "-c", "user.name=Example Writer", "-c", "user.email=writer@example.test", "-c", "commit.gpgsign=false"]
PAGES_BASE = "https://fiktiv-pages.github.io/trip-pages/"

PEOPLE_2027 = [
    dict(id="klara", name="Klara Beispiel", trips=["2027-05-seehausen"]),
    dict(id="lukas", name="Lukas Muster", trips=["2027-05-seehausen"]),
]


def _block(identifier: str, start: str, end: str, kind: str, **fields) -> dict:
    return dict(
        dict(
            id=identifier,
            start=start,
            end=end,
            kind=kind,
            certainty="estimated",
            place=None,
            text=None,
            mode=None,
            line=None,
            note=None,
            options=[],
            walk_minutes=None,
        ),
        **fields,
    )


def plan_2027() -> dict:
    return dict(
        id="2027-05-seehausen",
        title="林登湖两天（虚构 2027）",
        start="2027-05-14",
        end="2027-05-15",
        timezone="Europe/Berlin",
        areas=["Seehausen"],
        default_pace="relaxed",
        budgets={},
        people=[dict(id="klara", name="Klara Beispiel"), dict(id="lukas", name="Lukas Muster")],
        places=[
            dict(
                id="stay-linden",
                kind="hotel",
                name="Hotel Lindenhof Fiktiv",
                area="Seehausen",
                coords=[47.681234, 11.181234],
                name_local="Hotel Lindenhof Fiktiv, Seestrasse 9, 82418 Seehausen",
            ),
            dict(
                id="pier",
                kind="sight",
                name="虚构东码头",
                name_local="Oststeg Beispiel, Uferweg 2, 82418 Seehausen",
                area="Seehausen",
                coords=[47.6850, 11.1880],
            ),
        ],
        bookings=[
            dict(
                id="bk-1",
                date="2027-05-14",
                kind="lodging",
                status="booked",
                subject=["klara", "lukas"],
                place="stay-linden",
                fares=[],
                what="Hotel Lindenhof Fiktiv 一晚",
                confirmation_number="7788990011",
            )
        ],
        days=[
            dict(
                date="2027-05-14",
                title="抵达林登湖：湖岸散步",
                area="Seehausen",
                pace="relaxed",
                base="stay-linden",
                sunset="20:42",
                notes="下午在码头散步。",
                rain_plan="下雨去室内木雕馆",
                anchors=[dict(id="a1", time="14:00", text="办理入住", subject=["klara"], buffer_minutes=10)],
                candidates={},
                plans=[
                    dict(
                        id="P1",
                        name="主方案",
                        tracks=[
                            dict(
                                subject=["klara", "lukas"],
                                blocks=[_block("b1", "15:00", "17:00", "visit", place="pier", text="湖岸看船")],
                            )
                        ],
                    )
                ],
            ),
            dict(
                date="2027-05-15",
                title="返程日：上午环湖",
                area="Seehausen",
                pace="relaxed",
                base=None,
                sunset=None,
                notes=None,
                rain_plan=None,
                anchors=[],
                candidates={},
                plans=[
                    dict(
                        id="P1",
                        name="返程",
                        tracks=[
                            dict(
                                subject=["klara", "lukas"],
                                blocks=[_block("b2", "09:30", "11:00", "visit", place="pier", text="清晨看湖")],
                            )
                        ],
                    )
                ],
            ),
        ],
    )


def sample_log() -> dict:
    return dict(
        intro=dict(zh="路上实录。", en="Field notes."),
        pieces=[
            dict(
                id="rain-check",
                title=dict(zh="临时阵雨", en="Sudden shower"),
                when=dict(zh="2027-05-14 15:20", en="14 May 2027, 15:20"),
                said=[dict(time="15:20", zh="下雨了去哪", en="Where to go in the rain?")],
                then=dict(zh="翻看备选。", en="Checked the rain plan."),
                became=dict(zh="直接给出室内备选。", en="Shows the indoor backup right away."),
            )
        ],
    )


def trip_repo_2027(root: Path, plan: dict, *, share: dict | None = None) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / ".gitignore").write_text(".tripwright/\n", encoding="utf-8")
    (root / "tripwright.yaml").write_text(
        layout.dump(dict(format=1, current_trip=plan["id"], timezone="Europe/Berlin")),
        encoding="utf-8",
    )
    (root / "profile").mkdir(exist_ok=True)
    (root / "profile/people.yaml").write_text(layout.dump(PEOPLE_2027), encoding="utf-8")
    folder = root / "trips" / plan["id"]
    for rel, text in layout.plan_files(plan, plan["id"]).items():
        (folder / rel).parent.mkdir(parents=True, exist_ok=True)
        (folder / rel).write_text(text, encoding="utf-8")
    if share is not None:
        (folder / "share.yaml").write_text(layout.dump(share), encoding="utf-8")
    if not (root / ".git").exists():
        subprocess.run(["git", "init", "-q", "-b", "main", str(root)], check=True)
    subprocess.run([*GIT, "-C", str(root), "add", "-A"], check=True)
    subprocess.run([*GIT, "-C", str(root), "commit", "-q", "-m", "commit 2027 trip"], check=True)
    return root


def remote_files(bare: Path) -> dict[str, str]:
    names = subprocess.run(
        ["git", "-C", str(bare), "ls-tree", "-r", "--name-only", "main"],
        capture_output=True,
        text=True,
        check=True,
    )
    return {
        name: subprocess.run(
            ["git", "-C", str(bare), "show", f"main:{name}"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        for name in names.stdout.split()
    }


def _nav_slice(html: str) -> str:
    start = html.index('<nav class="days"')
    end = html.index("</nav>", start) + len("</nav>")
    return html[start:end]


def test_valid_extra_links_appear_at_end_of_top_nav_and_in_home_section(tmp_path):
    links = [
        dict(
            slug="budget-2027",
            title_zh="花费计算器",
            title_en="Budget calculator",
            href="../budget-2027/#calc",
        ),
        dict(
            slug="fares-2027",
            title_zh="车票比价",
            title_en="Fare comparison",
            href="https://fiktiv-pages.github.io/trip-pages/fares-2027/?currency=EUR",
        ),
    ]
    result = share_site(
        plan_2027(),
        tmp_path / "site",
        people=PEOPLE_2027,
        now=NOW,
        extras=dict(log=sample_log(), extra_links=links, pages_url=PAGES_BASE),
    )

    for page_name in ("index.html", "2027-05-14.html", "2027-05-15.html", "log.html"):
        html = (result["out"] / page_name).read_text(encoding="utf-8")
        nav = _nav_slice(html)
        pos_home = nav.index('href="index.html"')
        pos_log = nav.index('href="log.html"')
        pos_day2 = nav.index('href="2027-05-15.html"')
        pos_budget = nav.index('href="../budget-2027/#calc"')
        pos_fares = nav.index('href="https://fiktiv-pages.github.io/trip-pages/fares-2027/?currency=EUR"')
        assert pos_home < pos_log < pos_day2 < pos_budget < pos_fares, page_name
        assert '<span class="zh" lang="zh-CN">花费计算器</span><span class="en">Budget calculator</span>' in nav
        assert '<span class="zh" lang="zh-CN">车票比价</span><span class="en">Fare comparison</span>' in nav
        # Must not carry data-lang-link (share.js rewrites data-lang-link to pathname.split('/').pop())
        assert 'href="../budget-2027/#calc" data-lang-link' not in nav
    assert result["skipped_links"] == []

    home = (result["out"] / "index.html").read_text(encoding="utf-8")
    assert "另做的页" in home and "Other pages" in home
    extra_sec = home[home.index("另做的页"):]
    assert extra_sec.index('href="../budget-2027/#calc"') < extra_sec.index(
        'href="https://fiktiv-pages.github.io/trip-pages/fares-2027/?currency=EUR"'
    )
    day1 = (result["out"] / "2027-05-14.html").read_text(encoding="utf-8")
    assert "另做的页" not in day1


def test_without_extra_links_output_is_byte_for_byte_identical_to_pre_change():
    baseline_plain = {
        ".nojekyll": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
        ".tripwright-share": "3256d441a874347a7c8496dc75051f68df45036507b2451cf3221a40dfd12384",
        "2027-05-14.html": "b4ea4d755ef2ace9f8b74b0a97b5e0e3140a53b5aee24e0a99570bb11ec0474f",
        "2027-05-15.html": "1c9c747fd900bfa8c978701b79547b9378c649e401925456764fe62f8ecfefdd",
        "index.html": "e4a7131baec71adc9999d20547d73790c42c0fb5812848ca4971654141db616f",
        "robots.txt": "331ea9090db0c9f6f597bd9840fd5b171830f6e0b3ba1cb24dfa91f0c95aedc1",
    }
    baseline_with_log = {
        ".nojekyll": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
        ".tripwright-share": "3256d441a874347a7c8496dc75051f68df45036507b2451cf3221a40dfd12384",
        "2027-05-14.html": "7eda42107e5315184eef37e5fec36bbc4fe0410b4c459693305a512619cf619b",
        "2027-05-15.html": "4a2e9072911f6ebeb5c5fe214d19002cb017a71d46bdee221cb357234e1d203b",
        "index.html": "ccf12e1f1a2a211c5a718d03dacf86ea3857cca8af1920c9f4faab0725018f86",
        "log.html": "bd4b409c1817a382789e67eb6bb63a9a1a8f17298bac6878d4d1f741c4af2a71",
        "robots.txt": "331ea9090db0c9f6f597bd9840fd5b171830f6e0b3ba1cb24dfa91f0c95aedc1",
    }
    plan = plan_2027()
    rules = Rules.of(plan, PEOPLE_2027, redact=False)
    for extras in (None, {}, {"extra_links": []}):
        pages, _ = render_pages(plan, rules, now=NOW, extras=extras)
        digests = {k: hashlib.sha256(v.encode("utf-8")).hexdigest() for k, v in sorted(pages.items())}
        assert digests == baseline_plain
        assert "另做的页" not in pages["index.html"]
        assert 'id="extra-links"' not in pages["index.html"]

    for extras in ({"log": sample_log()}, {"log": sample_log(), "extra_links": []}):
        pages, _ = render_pages(plan, rules, now=NOW, extras=extras)
        digests = {k: hashlib.sha256(v.encode("utf-8")).hexdigest() for k, v in sorted(pages.items())}
        assert digests == baseline_with_log


def test_invalid_hrefs_are_skipped_not_rendered_and_explained_in_publish_receipts(tmp_path, capsys, monkeypatch):
    data = tmp_path / "data"
    monkeypatch.setenv("TRIPWRIGHT_DATA_DIR", str(data))
    bare = tmp_path / "public.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    connect(data, str(bare))
    cfg = json.loads(connection_file(data).read_text(encoding="utf-8"))
    cfg["pages_url"] = PAGES_BASE
    write_json(connection_file(data), cfg)

    key_val_1 = "k9" * 12
    key_val_2 = "s" + "k-" + "a" * 32
    key_val_3 = "9f" * 16

    links = [
        dict(slug="good-calc", title_zh="花费计算器", title_en="Budget calculator", href="../budget-2027/#calc"),
        dict(slug="other-host", title_zh="外部站", title_en="Other host", href="https://other.example.org/budget/"),
        dict(slug="js-link", title_zh="脚本", title_en="Script", href="javascript:alert(1)"),
        dict(slug="plain-http", title_zh="明文", title_en="Plain HTTP", href="http://fiktiv-pages.github.io/trip-pages/x"),
        dict(slug="proto-rel", title_zh="协议相对", title_en="Protocol relative", href="//other.example.org/x"),
        dict(slug="backslash-rel", title_zh="反斜杠", title_en="Backslash", href=r"\\other.example.org\x"),
        dict(slug="param-key", title_zh="带钥参数", title_en="Key param", href=f"../budget-2027/?api_key={key_val_1}"),
        dict(slug="token-val", title_zh="带令牌值", title_en="Token val", href=f"../budget-2027/?q={key_val_2}"),
        dict(slug="hex-val", title_zh="十六进制串", title_en="Hex key", href=f"../budget-2027/?u={key_val_3}"),
        dict(slug="good-calc", title_zh="重复标识", title_en="Duplicate slug", href="../dup-2027/"),
        dict(slug="missing-en", title_zh="缺英文", title_en="", href="../missing-2027/"),
    ]
    root = data / "tenants" / "personal" / "mirror"
    trip_repo_2027(
        root,
        plan_2027(),
        share=dict(publish=True, path="seehausen-27", extra_links=links),
    )

    outcome = publish(root, data_dir=data, now=NOW)
    assert outcome["ok"] is True and outcome["status"] == "published"
    skipped = {entry["slug"]: entry["why"] for entry in outcome["skipped_links"]}
    assert set(skipped) == {
        "other-host",
        "js-link",
        "plain-http",
        "proto-rel",
        "backslash-rel",
        "param-key",
        "token-val",
        "hex-val",
        "good-calc",
        "missing-en",
    }
    assert "domain" in skipped["other-host"].lower()
    assert "scheme" in skipped["js-link"].lower()
    assert "scheme" in skipped["plain-http"].lower() or "https" in skipped["plain-http"].lower()
    assert "key" in skipped["param-key"].lower() or "token" in skipped["param-key"].lower()
    assert "key" in skipped["token-val"].lower() or "token" in skipped["token-val"].lower()
    assert "key" in skipped["hex-val"].lower() or "token" in skipped["hex-val"].lower()
    assert "duplicate" in skipped["good-calc"].lower()

    files = remote_files(bare)
    assert "index.html" in files and "seehausen-27" not in files["index.html"] and "../budget-2027/#calc" not in files["index.html"]
    for name, html in files.items():
        if name.startswith("seehausen-27/") and name.endswith(".html"):
            assert "../budget-2027/#calc" in html
            for forbidden in ("other.example.org", "javascript:", "../dup-2027/", "../missing-2027/", key_val_1, key_val_2, key_val_3):
                assert forbidden not in html, (name, forbidden)

    serialized_outcome = json.dumps(outcome, ensure_ascii=False)
    for secret in (key_val_1, key_val_2, key_val_3):
        assert secret not in serialized_outcome

    [rep] = republish(root, data_dir=data, owner="local")
    assert rep["status"] == "published" and len(rep["skipped_links"]) == 10

    assert main(["--repo", str(root), "share", "status"]) == 0
    status_out = capsys.readouterr().out
    status_records = json.loads(status_out)
    assert len(status_records[0]["skipped_links"]) == 10
    for secret in (key_val_1, key_val_2, key_val_3):
        assert secret not in status_out

    store = Store(root / ".tripwright/state.sqlite")
    service = Tripwright(store)
    try:
        sync = service.state("local", "sync")
        assert len(sync["public_pages"][0]["skipped_links"]) == 10
    finally:
        service.jobs.stop()
        store.close()

    monkeypatch.setattr("tripwright.site.publish.connect", lambda *a, **kw: "Connected on main.")
    assert main(["--repo", str(root), "share", "connect", str(bare)]) == 0
    cli_out = capsys.readouterr().out
    assert "2027-05-seehausen: published — " in cli_out
    assert "skipped extra_links in trips/2027-05-seehausen/share.yaml" in cli_out
    assert "other-host" in cli_out and "js-link" in cli_out
    for secret in (key_val_1, key_val_2, key_val_3):
        assert secret not in cli_out

    # Fixing share.yaml clears skipped_links from the receipt and sync view
    trip_repo_2027(
        root,
        plan_2027(),
        share=dict(publish=True, path="seehausen-27", extra_links=[links[0]]),
    )
    clean_outcome = publish(root, data_dir=data, now=NOW)
    assert clean_outcome.get("skipped_links") is None
    store = Store(root / ".tripwright/state.sqlite")
    service = Tripwright(store)
    try:
        assert "skipped_links" not in service.state("local", "sync")["public_pages"][0]
    finally:
        service.jobs.stop()
        store.close()


def test_when_all_extra_links_are_invalid_or_not_a_list_home_section_is_omitted(tmp_path):
    bad = [dict(slug="bad-js", title_zh="坏链接", title_en="Bad link", href="javascript:void(0)")]
    result = share_site(plan_2027(), tmp_path / "site", people=PEOPLE_2027, now=NOW, extras=dict(extra_links=bad))
    assert len(result["skipped_links"]) == 1
    home = (result["out"] / "index.html").read_text(encoding="utf-8")
    assert "另做的页" not in home and "javascript:" not in home

    non_list = share_site(plan_2027(), tmp_path / "site2", people=PEOPLE_2027, now=NOW, extras=dict(extra_links="not-a-list"))
    assert len(non_list["skipped_links"]) == 1 and "list" in non_list["skipped_links"][0]["why"].lower()
    assert "另做的页" not in (non_list["out"] / "index.html").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "link_override, redact_mode, expected_category",
    [
        (dict(title_zh="花费（订单号 FX20270514A）"), False, "booking reference"),
        (dict(title_en="Budget (Passport No: X1234567)"), False, "identity document"),
        (dict(href="../booking-HM99887766A/#calc"), False, "booking reference"),
        (dict(href="../confirm-7788990011/"), False, "booking reference"),
        (dict(title_zh="花费 +43 660 1234567"), True, "phone number"),
        (dict(href="../contact-klara.beispiel@example.test/"), True, "email"),
        (dict(href="../order-1234567890123/"), True, "order-like identifier"),
    ],
)
def test_privacy_hits_in_extra_links_titles_or_href_block_build_and_preserve_previous_output(
    tmp_path, link_override, redact_mode, expected_category
):
    clean_link = dict(
        slug="budget-2027",
        title_zh="花费计算器",
        title_en="Budget calculator",
        href="../budget-2027/#calc",
    )
    first = share_site(
        plan_2027(),
        tmp_path / "site",
        people=PEOPLE_2027,
        now=NOW,
        redact=redact_mode,
        extras=dict(extra_links=[clean_link]),
    )
    before = {p.name: p.read_bytes() for p in first["out"].iterdir()}

    bad_link = dict(clean_link, **link_override)
    with pytest.raises(ShareBlocked) as caught:
        share_site(
            plan_2027(),
            tmp_path / "site",
            people=PEOPLE_2027,
            now=NOW,
            redact=redact_mode,
            extras=dict(extra_links=[bad_link]),
        )
    assert expected_category in caught.value.findings
    assert {p.name: p.read_bytes() for p in first["out"].iterdir()} == before


def test_custom_policy_word_in_extra_link_blocks_and_redact_rewrites_traveler_names_in_titles(tmp_path):
    denied_word = "Geheimwort"
    with pytest.raises(ShareBlocked) as caught:
        share_site(
            plan_2027(),
            tmp_path / "blocked",
            people=PEOPLE_2027,
            now=NOW,
            privacy_policy=Policy([denied_word]),
            extras=dict(
                extra_links=[
                    dict(slug="budget", title_zh="预算", title_en="Budget", href=f"../{denied_word}/")
                ]
            ),
        )
    assert list(caught.value.findings) == ["private word"]
    assert denied_word not in str(caught.value)

    redacted = share_site(
        plan_2027(),
        tmp_path / "redacted",
        people=PEOPLE_2027,
        now=NOW,
        redact=True,
        extras=dict(
            extra_links=[
                dict(
                    slug="budget-2027",
                    title_zh="Klara Beispiel 的花费表",
                    title_en="Klara Beispiel budget sheet",
                    href="../budget-2027/",
                )
            ]
        ),
    )
    home = (redacted["out"] / "index.html").read_text(encoding="utf-8")
    assert "Klara Beispiel" not in home
    assert "旅伴 A 的花费表" in home and "Traveler A budget sheet" in home


def test_publish_with_privacy_hit_in_extra_links_records_blocked_notice_without_values(tmp_path, monkeypatch):
    data = tmp_path / "data"
    monkeypatch.setenv("TRIPWRIGHT_DATA_DIR", str(data))
    bare = tmp_path / "public.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    connect(data, str(bare))

    repo = trip_repo_2027(
        tmp_path / "trip",
        plan_2027(),
        share=dict(
            publish=True,
            redact=True,
            extra_links=[
                dict(
                    slug="budget-2027",
                    title_zh="花费计算器",
                    title_en="Budget calculator",
                    href="../call-+436601234567/",
                )
            ],
        ),
    )
    with pytest.raises(ShareBlocked):
        publish(repo, data_dir=data, now=NOW)
    store = Store(repo / ".tripwright/state.sqlite")
    try:
        notices = open_notices(store, "local")
        assert [n["kind"] for n in notices] == ["share_blocked"]
        assert "1234567" not in json.dumps(notices, ensure_ascii=False)
    finally:
        store.close()
