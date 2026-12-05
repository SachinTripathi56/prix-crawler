from prix_crawler.content import detect_tech, intel_summary, looks_js_built, model_text, products_in_json, read_content, site_intel, to_markdown

PAGE = """
<html lang="en-IN"><head>
<title>Solestride | Running Shoes</title>
<meta name="description" content="Light running shoes made in India.">
<meta property="og:image" content="https://cdn.shopify.com/s/files/shoe.jpg">
<link rel="canonical" href="https://solestride.example/">
<script src="https://cdn.shopify.com/s/trekkie.js"></script>
<script src="https://checkout.razorpay.com/v1/checkout.js"></script>
<script>fbq('init', '123');</script>
<script type="application/ld+json">{"@context":"https://schema.org","@graph":[{"@type":"Organization","name":"Solestride"},{"@type":"WebSite"}]}</script>
<script id="__NEXT_DATA__" type="application/json">{"props":{"pageProps":{"items":[{"title":"Trail Runner","price":2499,"mrp":3299}]}}}</script>
</head><body>
<header><nav><a href="/collections/all">Shop</a></nav></header>
<div class="cookie-consent">We use cookies</div>
<main>
  <h1>Run lighter</h1>
  <p>Our <a href="/pages/about">story</a> started in Pune.</p>
  <ul><li>7-day returns</li><li>Free delivery over ₹999</li></ul>
  <img src="/shoe.png" alt="Trail Runner shoe">
  <p>Call 98765 43210 or 9999999999, mail care@solestride.example or abc@gmail.com</p>
</main>
<footer>
  <a href="https://www.instagram.com/solestride/">Instagram</a>
  <a href="https://www.facebook.com/sharer/sharer.php?u=x">Share</a>
  <a href="https://youtube.com/@solestride">YouTube</a>
  <a href="tel:+91-98765-43210">Call</a>
</footer>
</body></html>
"""


def test_markdown_keeps_main_content_and_drops_menus_and_banners() -> None:
    md = to_markdown(PAGE, "https://solestride.example/")
    assert md.startswith("# Run lighter")
    assert "[story](https://solestride.example/pages/about)" in md
    assert "- 7-day returns" in md
    assert "cookies" not in md and "Shop" not in md and "Instagram" not in md


def test_read_content_pulls_everything_out() -> None:
    c = read_content("https://solestride.example/", PAGE)
    assert c.title == "Solestride | Running Shoes"
    assert c.description == "Light running shoes made in India."
    assert c.language == "en-IN" and c.canonical == "https://solestride.example/"
    assert c.metadata["og:image"].endswith("shoe.jpg")
    assert c.schema_types == ["Organization", "WebSite"]
    assert {t["name"] for t in c.tech} >= {"Shopify", "Razorpay", "Meta Pixel", "Next.js"}
    assert c.socials == {"instagram": "https://www.instagram.com/solestride/", "youtube": "https://youtube.com/@solestride"}
    assert c.emails == ["care@solestride.example"]
    assert "+91-98765-43210" in c.phones and "9999999999" not in c.phones
    assert c.json_products[0] | {"source": ""} == {"name": "Trail Runner", "price": 2499.0, "was": 3299.0, "source": ""}
    assert c.headings == [{"level": 1, "text": "Run lighter"}]
    assert c.images == [{"src": "https://solestride.example/shoe.png", "alt": "Trail Runner shoe"}]
    assert "https://solestride.example/pages/about" in c.links_internal


def test_products_in_json_finds_nested_items_once() -> None:
    data = {"data": {"list": [{"name": "Tee", "selling_price": "₹599", "mrp": "999"}, {"name": "Tee", "selling_price": 599}, {"name": "x", "price": 1}, {"title": "Cap", "price": {"amount": 349}}]}}
    found = products_in_json(data, "api")
    assert [(p["name"], p["price"], p["was"]) for p in found] == [("Tee", 599.0, 999.0), ("Cap", 349.0, None)]


def test_js_shell_is_detected() -> None:
    assert looks_js_built('<div id="root"></div>', 0)
    assert looks_js_built("<div id=\"__next\"></div><p>Loading…</p>", 900)
    assert not looks_js_built("<main>" + "words " * 600 + "</main>", 3600)


def test_tech_detection_needs_real_signatures() -> None:
    assert detect_tech("<p>We love shopping</p>") == []
    assert [t["name"] for t in detect_tech('<script src="//cdn.shopify.com/x.js"></script>')] == ["Shopify"]


def test_site_intel_merges_pages_and_feeds_the_model() -> None:
    home = read_content("https://solestride.example/", PAGE)
    about = read_content("https://solestride.example/pages/about", '<html lang="en-IN"><body><main><h2>Our story</h2><a href="https://wa.me/919876543210">WhatsApp</a></main></body></html>')
    intel = site_intel([home, about], {"https://solestride.example/pages/about"})
    assert intel["tech"]["store platform"] == ["Shopify"]
    assert set(intel["socials"]) == {"instagram", "youtube", "whatsapp"}
    assert intel["pages"][1] == {"url": "https://solestride.example/pages/about", "title": "", "rendered": True, "headings": ["Our story"]}
    summary = intel_summary(intel)
    assert "Store platform: Shopify" in summary and "instagram" in summary


def test_model_text_drops_link_addresses() -> None:
    assert model_text("See [our story](https://x.example/about) ![logo](https://x.example/l.png)") == "See our story"


def test_a_banner_only_main_does_not_hide_the_page() -> None:
    html = "<body><main>Get the app</main><section><h2>New arrivals</h2>" + "<p>Linen shirts for summer days.</p>" * 10 + "</section></body>"
    assert "New arrivals" in to_markdown(html, "https://s.example/")
