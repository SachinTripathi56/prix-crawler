import json

from prix_crawler.extract import extract_page, summarise_site

PAGE = """
<html><head><title>Solestride Running Shoes</title><meta name="description" content="Light running shoes."></head>
<body><nav>Menu ₹99999</nav><main>
<h1>Run more, worry less</h1>
<p>Flat 20% off on all running shoes this week. Use code RUN20 at checkout.</p>
<p>Free shipping on orders above ₹999. Cash on Delivery available.</p>
<p>Easy 30-day returns, no questions asked.</p>
<p>Trail Runner ₹2,499 &nbsp; Road Runner Rs. 1,799.50</p>
</main><footer>© 2026</footer>
<script>var price = "₹1";</script></body></html>
"""


def kinds(page):
    return {f.kind: f.value for f in page.facts}


def test_extracts_proven_facts_from_text() -> None:
    page = extract_page("https://s.example/", PAGE)
    found = kinds(page)
    assert page.title == "Solestride Running Shoes"
    assert page.description == "Light running shoes."
    assert found["discount"] == {"percent": 20}
    assert found["coupon"] == {"code": "RUN20"}
    assert found["free_shipping"] == {"min_order": 999.0, "currency": "INR"}
    assert found["returns"] == {"days": 30}
    assert found["cod"] == {"available": True}
    amounts = sorted(f.value["amount"] for f in page.facts if f.kind == "price")
    assert amounts == [1799.5, 2499.0]  # nav, footer, script and the shipping threshold are ignored
    assert all(f.evidence.url == "https://s.example/" and f.evidence.quote for f in page.facts)
    assert "Menu" not in page.text


def test_structured_product_data_wins_over_text_prices() -> None:
    ld = {"@context": "https://schema.org", "@graph": [{"@type": "Product", "name": "Trail Runner", "offers": {"@type": "Offer", "price": "2499.00", "priceCurrency": "INR"}}]}
    html = f'<html><head><script type="application/ld+json">{json.dumps(ld)}</script></head><body><main>Only ₹5 today</main></body></html>'
    page = extract_page("https://s.example/p", html)
    products = [f.value for f in page.facts if f.kind == "product"]
    assert products == [{"name": "Trail Runner", "price": 2499.0, "currency": "INR"}]
    assert not [f for f in page.facts if f.kind == "price"]


def test_return_window_phrased_with_within() -> None:
    page = extract_page("https://s.example/r", "<main>You can request a refund within 15 days of delivery.</main>")
    assert kinds(page)["returns"] == {"days": 15}


def test_summary_rolls_up_with_evidence() -> None:
    summary = summarise_site([extract_page("https://s.example/", PAGE)])
    assert summary["currency"] == "INR"
    assert summary["price_low"]["value"] == 1799.5
    assert summary["price_high"]["value"] == 2499.0
    assert summary["returns"]["value"] == {"days": 30}
    assert summary["returns"]["evidence"]["url"] == "https://s.example/"
    assert summary["biggest_discount"]["value"] == {"percent": 20}


def test_thresholds_savings_and_unit_prices_are_not_prices() -> None:
    html = "<main>Free shipping on orders above ₹5,000. Save ₹200 today. Serum ₹0.96 / ml. Serum ₹549. Get ₹100 off. Fee of ₹49.</main>"
    amounts = [f.value["amount"] for f in extract_page("https://s.example/", html).facts if f.kind == "price"]
    assert amounts == [549.0]


def test_product_list_beats_text_prices_and_free_items_are_ignored() -> None:
    from prix_crawler.extract import catalog_page

    catalog = catalog_page("https://s.example", "https://s.example/products.json", [{"title": t, "handle": t, "variants": [{"price": p}]} for t, p in (("free gift", "0"), ("a", "300"), ("b", "500"), ("c", "700"))], "INR")
    text = extract_page("https://s.example/faq", "<main>Bundle ₹5 only. Mega pack ₹9,999.</main>")
    summary = summarise_site([text, catalog])
    assert (summary["price_low"]["value"], summary["price_median"]["value"], summary["price_high"]["value"]) == (300.0, 500.0, 700.0)


def test_empty_page_does_not_crash() -> None:
    summary = summarise_site([extract_page("https://s.example/", "")])
    assert summary["price_low"] is None and summary["returns"] is None


def test_words_ending_in_rs_are_not_rupees() -> None:
    page = extract_page("https://s.example/collections/audio", "<main>10mm Drivers 3.5mm Jack. Working Hours 10:30 AM. Sale price ₹449</main>")
    assert [f.value["amount"] for f in page.facts if f.kind == "price"] == [449.0]


def test_fees_and_policy_pages_are_not_product_prices() -> None:
    fee = extract_page("https://s.example/", "<main>Shipping charges Rs 30 levied on orders below Rs 499. Shoes ₹1,299. COD ₹49 per order.</main>")
    assert [f.value["amount"] for f in fee.facts if f.kind == "price"] == [1299.0]
    policy = extract_page("https://s.example/pages/return-policy", "<main>Reverse pickup costs ₹99. 30-day returns.</main>")
    assert not [f for f in policy.facts if f.kind == "price"]
    assert [f.value for f in policy.facts if f.kind == "returns"] == [{"days": 30}]


def test_products_loaded_by_javascript_become_facts_with_page_currency() -> None:
    payloads = [{"url": "https://s.example/api/products", "data": {"products": [{"name": "Runner", "price": 1999, "mrp": 2499}]}}]
    page = extract_page("https://s.example/", "<main>Runner now ₹1,999</main>", payloads)
    products = [f for f in page.facts if f.kind == "product"]
    assert [p.value for p in products] == [{"name": "Runner", "price": 1999.0, "currency": "INR"}]
    assert "data the page loaded" in products[0].evidence.quote
    assert page.content is not None and page.content.markdown == "Runner now ₹1,999"


def test_json_prices_in_paise_are_scaled_to_match_the_page() -> None:
    payloads = [
        {"url": "https://s.example/cart.js", "data": {"items": [{"title": "Buds", "price": 249900}, {"title": "Watch", "price": 199900}]}},
        {"url": "https://s.example/ads.json", "data": {"items": [{"name": "Unshown thing", "price": 12345}]}},
    ]
    page = extract_page("https://s.example/", "<main>Buds ₹2,499 · Watch ₹1,999</main>", payloads)
    assert sorted(f.value["price"] for f in page.facts if f.kind == "product") == [1999.0, 2499.0]
