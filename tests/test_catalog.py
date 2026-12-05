import asyncio

import httpx

from prix_crawler.extract import catalog_page, extract_page, summarise_site, text_currency
from prix_crawler.reader import SiteReader

PRODUCTS = {
    "products": [
        {"title": "Trail Runner", "handle": "trail-runner", "product_type": "Shoes", "variants": [{"price": "2499.00", "compare_at_price": "3299.00"}, {"price": "2599.00"}]},
        {"title": "Socks", "handle": "socks", "variants": [{"price": "299.00", "compare_at_price": None}]},
        {"title": "", "variants": [{"price": "1"}]},
    ]
}


def test_catalog_becomes_product_and_discount_facts() -> None:
    page = catalog_page("https://s.example", "https://s.example/products.json?limit=250", PRODUCTS["products"], "INR")
    products = [f for f in page.facts if f.kind == "product"]
    assert [p.value for p in products] == [
        {"name": "Trail Runner", "price": 2499.0, "currency": "INR"},
        {"name": "Socks", "price": 299.0, "currency": "INR"},
    ]
    assert products[0].evidence.url == "https://s.example/products/trail-runner"
    assert [f.value for f in page.facts if f.kind == "discount"] == [{"percent": 24}]
    summary = summarise_site([page])
    assert summary["price_low"]["value"] == 299.0 and summary["products_found"] == 2


def test_equal_prices_do_not_break_summary() -> None:
    same = [{"title": n, "handle": n, "variants": [{"price": "999"}]} for n in ("a", "b", "c")]
    summary = summarise_site([catalog_page("https://s.example", "https://s.example/products.json", same, "INR")])
    assert summary["price_low"]["value"] == summary["price_high"]["value"] == 999.0


def test_text_currency_comes_from_page_prices() -> None:
    assert text_currency([extract_page("https://s.example/", "<main>Shoes from ₹999 and ₹1,499</main>")]) == "INR"
    assert text_currency([extract_page("https://s.example/", "<main>No prices</main>")]) is None


def test_reader_fetches_catalog_when_robots_allows() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /cart\n")
        if request.url.path == "/products.json":
            return httpx.Response(200, json=PRODUCTS)
        return httpx.Response(200, html="<main>Home</main>")

    async def run():
        reader = SiteReader(user_agent="test", delay_seconds=0, transport=httpx.MockTransport(handler), resolver=lambda h: ["93.184.216.34"])
        try:
            return await reader.read_site("https://shop.example")
        finally:
            await reader.close()

    result = asyncio.run(run())
    assert len(result.catalog) == 3
    assert result.catalog_url == "https://shop.example/products.json?limit=250"


def test_reader_skips_catalog_when_robots_blocks() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /products.json\n")
        if request.url.path == "/products.json":
            raise AssertionError("must not be fetched")
        return httpx.Response(200, html="<main>Home</main>")

    async def run():
        reader = SiteReader(user_agent="test", delay_seconds=0, transport=httpx.MockTransport(handler), resolver=lambda h: ["93.184.216.34"])
        try:
            return await reader.read_site("https://shop.example")
        finally:
            await reader.close()

    assert asyncio.run(run()).catalog == []
