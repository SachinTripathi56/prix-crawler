"""Turn a fetched HTML page into clean text plus facts we can prove.

Every fact keeps the page address and the exact words it came from, so nothing
shown to a user is a claim without a source. This step uses no AI model."""

import json
import re
from dataclasses import asdict, dataclass, field
from typing import Any

from selectolax.lexbor import LexborHTMLParser as HTMLParser

from .content import PageContent, read_content

MAX_TEXT = 20_000
DROP_TAGS = "script, style, noscript, svg, template, iframe, form, nav, footer, [aria-hidden=true]"

CURRENCY = {"₹": "INR", "rs": "INR", "rs.": "INR", "inr": "INR", "$": "USD", "usd": "USD", "€": "EUR", "eur": "EUR", "£": "GBP", "gbp": "GBP"}
# Word currencies need a word start, or "Drivers 3.5mm" and "Hours 10:30" read as rupees.
PRICE_RE = re.compile(r"(₹|\$|€|£|\b(?:rs\.?|inr|usd|eur|gbp))\s?(\d{1,3}(?:,\d{2,3})+|\d+)(?:\.(\d{1,2}))?(?![\d:]|\s?(?:mm|cm|ml|mah|gb|hrs?)\b)", re.I)
PERCENT_OFF_RE = re.compile(r"(?:flat|upto|up to|get|save|extra)?\s*(\d{1,2})\s?%\s?(?:off|discount)", re.I)
FREE_SHIP_RE = re.compile(r"free (?:shipping|delivery)(?:[^.\n]{0,40}?(?:above|over|on orders (?:above|over|of)|orders over|min(?:imum)?(?: order)?(?: of)?)\s*(₹|\brs\.?|\binr|\$|€|£)\s?(\d[\d,]*))?", re.I)
RETURN_RE = re.compile(r"(\d{1,3})[\s-]*(?:day|days)\s*(?:easy\s*|free\s*|hassle[- ]free\s*|no[- ]questions[- ]asked\s*)*(?:returns?|exchanges?|return\s*(?:and|&)\s*exchange|refunds?|money[- ]back)", re.I)
RETURN_WITHIN_RE = re.compile(r"(?:return|exchange|refund)[^.\n]{0,40}?within\s*(\d{1,3})\s*days", re.I)
COD_RE = re.compile(r"\b(cash on delivery|COD available|COD)\b", re.I)
NOT_A_PRICE_BEFORE = re.compile(r"(above|over|below|under|exceeds?|orders? of|min(imum)?|save|worth|off|upto|up to|cashback|shipping|delivery|charges?|fees?|cost|levied)\s*(of\s*)?$")
NOT_A_PRICE_AFTER = re.compile(r"\s*(/|per\s)\s*(ml|g|gm|kg|l|unit|piece|pc|wash|day|month|order)\b|\s*off\b")
# Policy and help pages quote fees ("Rs 30 shipping on orders below Rs 499"), not product prices.
POLICY_PAGE = re.compile(r"polic|return|refund|shipping|delivery|terms|faq|help|support|exchange", re.I)
CODE_RE = re.compile(r"\b(?i:use|apply)\s+(?i:the\s+)?(?i:code)[:\s]+([A-Z0-9]{3,20})\b")


@dataclass
class Evidence:
    url: str
    quote: str


@dataclass
class Fact:
    kind: str  # price, discount, free_shipping, returns, cod, coupon, product
    value: Any
    evidence: Evidence


@dataclass
class PageData:
    url: str
    title: str
    description: str
    text: str
    facts: list[Fact] = field(default_factory=list)
    content: PageContent | None = None  # markdown, tech stack, contacts, structured data

    def facts_dict(self) -> list[dict[str, Any]]:
        return [asdict(f) for f in self.facts]


def _snippet(text: str, start: int, end: int, pad: int = 70) -> str:
    a, b = max(0, start - pad), min(len(text), end + pad)
    return ("…" if a else "") + " ".join(text[a:b].split()) + ("…" if b < len(text) else "")


def _money(symbol: str, whole: str, cents: str | None) -> tuple[str, float]:
    currency = CURRENCY.get(symbol.lower().strip(), "UNKNOWN")
    return currency, float(whole.replace(",", "") + ("." + cents if cents else ""))


def _walk_ld(node: Any) -> list[dict[str, Any]]:
    """Find every schema.org Product in a JSON-LD blob, however deeply nested."""
    found: list[dict[str, Any]] = []
    if isinstance(node, list):
        for item in node:
            found += _walk_ld(item)
    elif isinstance(node, dict):
        kind = node.get("@type")
        kinds = kind if isinstance(kind, list) else [kind]
        if "Product" in kinds or "ProductGroup" in kinds:
            found.append(node)
        for key in ("@graph", "itemListElement", "item", "hasVariant", "mainEntity"):
            if key in node:
                found += _walk_ld(node[key])
    return found


def _ld_products(tree: HTMLParser, url: str) -> list[Fact]:
    facts: list[Fact] = []
    for script in tree.css('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.text(strip=True) or "null")
        except json.JSONDecodeError:
            continue
        for product in _walk_ld(data)[:60]:
            offers = product.get("offers") or {}
            offers = offers[0] if isinstance(offers, list) and offers else offers
            if not isinstance(offers, dict):
                continue
            price = offers.get("price") or offers.get("lowPrice")
            try:
                value = float(str(price).replace(",", ""))
            except (TypeError, ValueError):
                continue
            name = str(product.get("name") or "").strip()[:120]
            currency = str(offers.get("priceCurrency") or "UNKNOWN")
            facts.append(Fact("product", {"name": name, "price": value, "currency": currency}, Evidence(url, f"{name}: {currency} {value:g} (structured product data)")))
    return facts


def _shown_prices(tree: HTMLParser) -> set[float]:
    body = tree.body.text(separator=" ") if tree.body else ""
    return {_money(m.group(1), m.group(2), m.group(3))[1] for m in PRICE_RE.finditer(body)}


def _json_products(content: PageContent, shown: set[float]) -> list[Fact]:
    """Products a JavaScript page loaded as JSON, kept only when the page shows the price.

    Shop data often counts in paise or cents (Rs 2,499 stored as 249900), so each source
    gets the scale under which its prices match the page, and a source that matches
    under neither is left out. The currency comes from the page's own prices."""
    by_source: dict[str, list[dict[str, Any]]] = {}
    for item in content.json_products[:200]:
        by_source.setdefault(item["source"], []).append(item)
    facts = []
    for items in by_source.values():
        matches = {scale: sum(1 for i in items if round(i["price"] / scale, 2) in shown) for scale in (1, 100)}
        scale = max(matches, key=matches.get)
        if not matches[scale]:
            continue
        for item in items:
            price = round(item["price"] / scale, 2)
            was = round(item["was"] / scale, 2) if item.get("was") else None
            quote = f"{item['name']}: {price:g}" + (f" (was {was:g})" if was else "") + " (data the page loaded)"
            facts.append(Fact("product", {"name": item["name"][:120], "price": price, "currency": "UNKNOWN"}, Evidence(content.url, quote)))
    return facts[:120]


def extract_page(url: str, html: str, json_payloads: list[dict[str, Any]] | None = None) -> PageData:
    content = read_content(url, html, json_payloads)
    tree = HTMLParser(html)
    title = (tree.css_first("title").text(strip=True) if tree.css_first("title") else "")[:300]
    meta = tree.css_first('meta[name="description"]') or tree.css_first('meta[property="og:description"]')
    description = ((meta.attributes.get("content") if meta else "") or "").strip()[:500]

    facts = _ld_products(tree, url) or _json_products(content, _shown_prices(tree))

    for node in tree.css(DROP_TAGS):
        node.decompose()
    main = tree.css_first("main")
    # Some sites wrap only a banner in <main>; then the whole page is the content.
    root = main if main is not None and len(main.text(strip=True)) >= 200 else tree.body
    text = root.text(separator="\n", strip=True) if root else ""
    text = re.sub(r"\n{2,}", "\n", re.sub(r"[ \t]+", " ", text))[:MAX_TEXT]

    seen: set[tuple[str, str]] = set()

    def add(kind: str, value: Any, m: re.Match[str]) -> None:
        key = (kind, json.dumps(value, sort_keys=True))
        if key in seen:
            return
        seen.add(key)
        facts.append(Fact(kind, value, Evidence(url, _snippet(text, m.start(), m.end()))))

    if not any(f.kind == "product" for f in facts) and not POLICY_PAGE.search(url.split("://", 1)[-1].partition("/")[2]):
        for m in list(PRICE_RE.finditer(text))[:60]:
            before = text[max(0, m.start() - 28) : m.start()].lower()
            after = text[m.end() : m.end() + 12].lower()
            if NOT_A_PRICE_BEFORE.search(before) or NOT_A_PRICE_AFTER.match(after):
                continue  # thresholds, savings and unit prices are not product prices
            currency, amount = _money(m.group(1), m.group(2), m.group(3))
            if 0 < amount < 10_000_000:
                add("price", {"amount": amount, "currency": currency}, m)
    for m in PERCENT_OFF_RE.finditer(text):
        pct = int(m.group(1))
        if 0 < pct <= 90:
            add("discount", {"percent": pct}, m)
    for m in FREE_SHIP_RE.finditer(text):
        threshold = _money(m.group(1), m.group(2), None) if m.group(1) else None
        add("free_shipping", {"min_order": threshold[1] if threshold else None, "currency": threshold[0] if threshold else None}, m)
    for m in list(RETURN_RE.finditer(text)) + list(RETURN_WITHIN_RE.finditer(text)):
        days = int(m.group(1))
        if 0 < days <= 365:
            add("returns", {"days": days}, m)
    for m in COD_RE.finditer(text):
        add("cod", {"available": True}, m)
        break
    for m in CODE_RE.finditer(text):
        add("coupon", {"code": m.group(1)}, m)

    if currency := _guess_currency(facts, text):
        for f in facts:
            if f.kind == "product" and f.value["currency"] == "UNKNOWN":
                f.value["currency"] = currency
    return PageData(url=url, title=title, description=description, text=text, facts=facts, content=content)


def _guess_currency(facts: list[Fact], text: str) -> str | None:
    known = [f.value.get("currency") for f in facts if isinstance(f.value, dict) and f.value.get("currency") not in (None, "UNKNOWN")]
    known += [CURRENCY.get(m.group(1).lower().strip(), "UNKNOWN") for m in PRICE_RE.finditer(text[:MAX_TEXT])]
    known = [c for c in known if c != "UNKNOWN"]
    return max(set(known), key=known.count) if known else None


def text_currency(pages: list[PageData]) -> str | None:
    counts: dict[str, int] = {}
    for p in pages:
        for f in p.facts:
            c = f.value.get("currency") if isinstance(f.value, dict) else None
            if c and c != "UNKNOWN":
                counts[c] = counts.get(c, 0) + 1
    return max(counts, key=counts.get) if counts else None


def catalog_page(site: str, catalog_url: str, products: list[dict[str, Any]], currency: str | None) -> PageData:
    """Turn a Shopify product list into a page of product facts.
    The list carries no currency, so it takes the one the store's pages show."""
    facts: list[Fact] = []
    lines: list[str] = []
    for product in products[:250]:
        title = str(product.get("title") or "").strip()[:120]
        variants = [v for v in product.get("variants") or [] if isinstance(v, dict)]
        prices, was = [], []
        for v in variants:
            try:
                prices.append(float(v.get("price")))
                if v.get("compare_at_price"):
                    was.append(float(v["compare_at_price"]))
            except (TypeError, ValueError):
                continue
        if not title or not prices:
            continue
        price, original = min(prices), max(was) if was else None
        handle = str(product.get("handle") or "")
        url = f"{site}/products/{handle}" if handle else catalog_url
        quote = f"{title}: {currency or ''} {price:g}" + (f" (was {original:g})" if original and original > price else "") + " — store's public product list"
        facts.append(Fact("product", {"name": title, "price": price, "currency": currency or "UNKNOWN"}, Evidence(url, quote.strip())))
        if original and original > price:
            pct = round((1 - price / original) * 100)
            if 0 < pct <= 90:
                facts.append(Fact("discount", {"percent": pct}, Evidence(url, quote.strip())))
        lines.append(f"{title}: {price:g}" + (f" (was {original:g})" if original and original > price else ""))
        kind = str(product.get("product_type") or "").strip()
        if kind:
            lines[-1] += f" [{kind}]"
    return PageData(url=catalog_url, title="Product list", description="", text="\n".join(lines)[:MAX_TEXT], facts=facts)


def summarise_site(pages: list[PageData]) -> dict[str, Any]:
    """Roll page facts up into one row per site, keeping evidence for each value."""
    # A real product list beats prices spotted in page text, which mix in bundles,
    # thresholds and unit prices. Free items (price 0) say nothing about pricing.
    products = [(f.value["price"], f.value["currency"], f.evidence) for p in pages for f in p.facts if f.kind == "product" and f.value["price"] > 0]
    text_prices = [(f.value["amount"], f.value["currency"], f.evidence) for p in pages for f in p.facts if f.kind == "price" and f.value["amount"] > 0]
    prices = products if len(products) >= 3 else products + text_prices
    currencies = sorted({c for _, c, _ in prices if c != "UNKNOWN"})
    main_currency = max(currencies, key=lambda c: sum(1 for _, x, _ in prices if x == c)) if currencies else None
    values = sorted(((v, e) for v, c, e in prices if c == main_currency or main_currency is None), key=lambda ve: ve[0])

    def first(kind: str) -> Fact | None:
        return next((f for p in pages for f in p.facts if f.kind == kind), None)

    def best(kind: str, key: str, pick=max) -> Fact | None:
        found = [f for p in pages for f in p.facts if f.kind == kind and f.value.get(key) is not None]
        return pick(found, key=lambda f: f.value[key]) if found else None

    summary: dict[str, Any] = {
        "pages_read": len(pages),
        "products_found": sum(1 for p in pages for f in p.facts if f.kind == "product"),
        "currency": main_currency,
        "price_low": None,
        "price_median": None,
        "price_high": None,
    }
    if values:
        mid = values[len(values) // 2]
        summary["price_low"] = {"value": values[0][0], "evidence": asdict(values[0][1])}
        summary["price_median"] = {"value": mid[0], "evidence": asdict(mid[1])}
        summary["price_high"] = {"value": values[-1][0], "evidence": asdict(values[-1][1])}
    for kind, picked in (
        ("biggest_discount", best("discount", "percent")),
        ("free_shipping", first("free_shipping")),
        ("returns", best("returns", "days")),
        ("cod", first("cod")),
        ("coupon", first("coupon")),
    ):
        summary[kind] = {"value": picked.value, "evidence": asdict(picked.evidence)} if picked else None
    return summary
