import asyncio

import httpx
import pytest

from prix_crawler.reader import SiteReader, pick_links, score_link
from prix_crawler.urls import UnsafeAddress, check_public, normalise_site

PUBLIC = lambda host: ["93.184.216.34"]  # noqa: E731


@pytest.mark.parametrize(
    "raw, expected",
    [("Store.com", "https://store.com"), ("https://www.store.com/shop?x=1", "https://www.store.com"), ("http://a.co.in", "http://a.co.in")],
)
def test_normalise_site(raw: str, expected: str) -> None:
    assert normalise_site(raw) == expected


@pytest.mark.parametrize("raw", ["", "ftp://store.com", "localhost", "store", "https://user:pw@store.com", "store.com:8080", "a b.com"])
def test_normalise_site_rejects(raw: str) -> None:
    with pytest.raises(UnsafeAddress):
        normalise_site(raw)


@pytest.mark.parametrize("ip", ["127.0.0.1", "10.0.0.5", "192.168.1.1", "169.254.169.254", "::1", "::ffff:10.0.0.1", "100.64.0.1"])
def test_private_addresses_are_blocked(ip: str) -> None:
    with pytest.raises(UnsafeAddress):
        check_public("https://evil.example", resolver=lambda host: [ip])


def test_public_address_passes() -> None:
    check_public("https://store.example", resolver=PUBLIC)


def test_link_scoring_prefers_useful_pages() -> None:
    assert score_link("https://s.com/pages/pricing") > score_link("https://s.com/pages/about-us")
    assert score_link("https://s.com/cart") == -1
    assert score_link("https://s.com/img/a.png") == -1
    assert score_link("https://s.com/random") == -1


def test_pick_links_keeps_same_site_only() -> None:
    html = '<a href="/collections/all">All</a><a href="https://other.com/shop">x</a><a href="/about">About</a><a href="#top">t</a>'
    assert pick_links("https://s.com/", html, "https://s.com", 5) == ["https://s.com/collections/all", "https://s.com/about"]


def fake_site(redirect_to: str | None = None) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /pages/about\n")
        if path == "/" and redirect_to:
            return httpx.Response(301, headers={"location": redirect_to})
        if path == "/":
            return httpx.Response(200, html='<a href="/collections/shoes">Shoes</a><a href="/pages/about">About</a><a href="/policies/returns">Returns</a>')
        return httpx.Response(200, html=f"<h1>{path}</h1>")

    return httpx.MockTransport(handler)


def test_read_site_obeys_robots_and_collects_pages() -> None:
    async def run():
        reader = SiteReader(user_agent="test", delay_seconds=0, transport=fake_site(), resolver=PUBLIC)
        try:
            return await reader.read_site("https://shop.example")
        finally:
            await reader.close()

    result = asyncio.run(run())
    urls = [p.url for p in result.pages]
    assert urls == ["https://shop.example/", "https://shop.example/collections/shoes", "https://shop.example/policies/returns"]
    assert any("robots.txt" in s for s in result.skipped)


def test_redirect_to_private_address_is_blocked() -> None:
    def resolver(host: str) -> list[str]:
        return ["127.0.0.1"] if host == "internal.example" else ["93.184.216.34"]

    async def run():
        reader = SiteReader(user_agent="test", delay_seconds=0, transport=fake_site("http://internal.example/"), resolver=resolver)
        try:
            await reader.read_site("https://shop.example")
        finally:
            await reader.close()

    with pytest.raises(UnsafeAddress):
        asyncio.run(run())


# ---------- sitemap, page picking and the browser fallback ----------

from datetime import UTC, datetime  # noqa: E402

from prix_crawler.browser import BrowserRenderer, BrowserUnavailable, RenderedPage  # noqa: E402

SHELL = '<html><body><div id="root"></div><script src="/app.js"></script></body></html>'


def test_long_product_names_and_locale_copies_are_not_picked() -> None:
    assert score_link("https://s.com/men/graphic-tee-offers-an-urban-look-and-comfort/123/buy") == -1
    assert score_link("https://s.com/en-my/collections/sale") == -1
    assert score_link("https://s.com/pages/return-policy") > 0


class FakeRenderer:
    def __init__(self, fail: bool = False) -> None:
        self.calls: list[str] = []
        self.fail = fail

    async def render(self, url: str, **_) -> RenderedPage:
        self.calls.append(url)
        if self.fail:
            raise BrowserUnavailable("no chromium")
        body = '<main><h1>Rendered</h1>' + "<p>Real words about shoes.</p>" * 40 + '<a href="/pages/shipping">Shipping</a></main>'
        return RenderedPage(url, 200, body, datetime.now(UTC), json_payloads=[{"url": url, "data": {"items": [{"name": "Shoe", "price": 999}]}}])


def shop(robots: str = "User-agent: *\nSitemap: https://www.shop.example/sitemap_index.xml\n") -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        host, path = request.url.host, request.url.path
        if host == "shop.example":
            return httpx.Response(301, headers={"location": "https://www.shop.example" + path})
        if path == "/robots.txt":
            return httpx.Response(200, text=robots)
        if path == "/sitemap_index.xml":
            return httpx.Response(200, text="<sitemapindex><sitemap><loc>https://www.shop.example/sitemap_pages.xml</loc></sitemap></sitemapindex>", headers={"content-type": "application/xml"})
        if path == "/sitemap_pages.xml":
            return httpx.Response(200, text="<urlset><url><loc>https://www.shop.example/pages/pricing</loc></url><url><loc><![CDATA[https://www.shop.example/policies/refund-policy]]></loc></url></urlset>", headers={"content-type": "application/xml"})
        return httpx.Response(200, html=SHELL)

    return httpx.MockTransport(handler)


def read(transport, renderer=None, mode="auto"):
    async def run():
        reader = SiteReader(user_agent="test", delay_seconds=0, transport=transport, resolver=PUBLIC, renderer=renderer, render_mode=mode)
        try:
            return await reader.read_site("https://shop.example")
        finally:
            await reader.close()

    return asyncio.run(run())


def test_js_pages_are_rendered_and_sitemap_pages_are_read() -> None:
    renderer = FakeRenderer()
    result = read(shop(), renderer)
    urls = [p.url for p in result.pages]
    assert urls[0] == "https://www.shop.example/"
    assert "https://www.shop.example/pages/pricing" in urls and "https://www.shop.example/policies/refund-policy" in urls
    assert all(p.rendered for p in result.pages)
    assert result.pages[0].json_payloads[0]["data"]["items"][0]["name"] == "Shoe"
    assert result.sitemap_urls == 2


def test_robots_is_read_from_the_host_the_site_lands_on() -> None:
    result = read(shop("User-agent: *\nDisallow: /pages/\nSitemap: https://www.shop.example/sitemap_index.xml\n"), FakeRenderer())
    assert all("/pages/" not in p.url for p in result.pages)
    assert any("pages/pricing (blocked by robots.txt)" in s for s in result.skipped)


def test_missing_browser_falls_back_to_plain_html_once() -> None:
    renderer = FakeRenderer(fail=True)
    result = read(shop(), renderer)
    assert len(renderer.calls) == 1  # not retried for every page
    assert not any(p.rendered for p in result.pages)
    assert any("playwright install chromium" in n for n in result.notes)


def test_never_mode_does_not_open_the_browser() -> None:
    renderer = FakeRenderer()
    read(shop(), renderer, mode="never")
    assert renderer.calls == []


def test_browser_refuses_private_addresses_before_starting() -> None:
    renderer = BrowserRenderer(user_agent="test", resolver=lambda host: ["10.0.0.1"])
    with pytest.raises(UnsafeAddress):
        asyncio.run(renderer.render("https://intranet.example/"))
    assert renderer._thread is None


def test_page_sitemaps_are_opened_before_product_sitemaps() -> None:
    from prix_crawler.reader import sitemap_order

    ordered = sitemap_order(["https://s.com/sitemap-products-1.xml", "https://s.com/sitemap.xml", "https://s.com/sitemap-static-pages.xml", "https://s.com/sitemap-collections.xml"])
    assert ordered == ["https://s.com/sitemap-static-pages.xml", "https://s.com/sitemap-collections.xml", "https://s.com/sitemap.xml", "https://s.com/sitemap-products-1.xml"]


def test_one_page_of_each_kind_even_when_deeper() -> None:
    html = '<a href="/men-fast-delivery/buy">Fast</a><a href="/return-exchange-policy">Returns</a><a href="/gift-card/about">Gift</a><a href="/about-us">About</a>'
    picked = pick_links("https://s.com/", html, "https://s.com", 2)
    assert picked == ["https://s.com/return-exchange-policy", "https://s.com/about-us"]
