"""The page hint fires on asks for a trip page or link, not on official pages or fare links (PR #44 review R6)."""
from __future__ import annotations

import pytest

from tripwright.service import asks_page

# A judge found these four asks set off the "make the trip page with propose/commit" hint (2026-12-16): "网页" was
# matched inside "官网页面", and the bare "链接" only looked at the character right before it, so "机票的链接" passed.
NOT_TRIP_PAGE = (
    "官网页面",
    "看一下官网页面上的营业时间",
    "官方网页上写几点开门",
    "机票的链接",
    "搜一下机票的链接",
    "比价链接",
    "给我比价链接",
    "酒店官网的链接",
    "把订票网页发我",
    "车票预订的链接给我",
    "把这些订票页面留下来我看一下",
    "官方网站的链接",
    "官方网页的链接",
    "比价网站的链接",
    "酒店预订页面的链接",
    "门票的链接",
    "航班的链接",
    "车站发的链接",
    "给我门票的链接",
    "发我官方网站的链接",
    "Is there a Vio link?",
    "Give me booking links for Paris",
)

TRIP_PAGE = (
    "帮我生成一个行程网页",
    "给我这个行程的页面",
    "把行程链接发给我",
    "做个网页",
    "网页版行程发我",
    "给我链接",
    "链接发我",
    "机票订好了，链接发我",
    "比价完了之后给我个链接",
    "酒店选好了，把行程网页发我",
    "有没有行程的链接",
    "Make a web page for this trip",
    "Can I get a shareable link?",
    "Publish this trip",
)


@pytest.mark.parametrize("text", NOT_TRIP_PAGE)
def test_official_pages_and_fare_links_do_not_set_off_the_page_hint(text):
    assert not asks_page(text)


@pytest.mark.parametrize("text", TRIP_PAGE)
def test_trip_page_asks_still_set_off_the_page_hint(text):
    assert asks_page(text)
