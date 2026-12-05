"""Everything we can learn from one page, without an AI model.

- markdown of the main content (menus, footers, cookie banners and scripts removed)
- metadata: title, description, canonical, language, Open Graph and Twitter cards
- headings outline, internal and external links, images with alt text
- structured data: JSON-LD (schema.org), embedded app state (Next.js, Nuxt, Shopify)
- tech stack: shop platform, frameworks, analytics, ads, payments, chat, reviews
- contacts: emails, phone numbers, social profiles, WhatsApp
- products found in JSON the page loaded (JavaScript stores often load prices this way)"""

import json
import re
from dataclasses import asdict, dataclass, field
from typing import Any
from urllib.parse import urljoin, urlsplit

from markdownify import markdownify
from selectolax.lexbor import LexborHTMLParser as HTMLParser

from .urls import clean_link, site_key

MAX_MARKDOWN = 30_000
NOISE = (
    "script, style, noscript, svg, template, iframe, canvas, form, nav, footer, header, aside, dialog, "
    "[aria-hidden=true], [role=navigation], [role=banner], [role=contentinfo], [role=dialog], [hidden]"
)
NOISE_HINTS = re.compile(r"cookie|consent|gdpr|newsletter|popup|modal|announcement|drawer|breadcrumb|skip-link|visually-hidden|sr-only", re.I)

# (name, category, pattern searched in the raw HTML)
TECH: list[tuple[str, str, str]] = [
    ("Shopify", "store platform", r"cdn\.shopify\.com|Shopify\.theme|myshopify\.com"),
    ("WooCommerce", "store platform", r"woocommerce|wc-ajax"),
    ("Magento", "store platform", r"Magento_|mage/cookies|/static/version\d+/frontend/"),
    ("BigCommerce", "store platform", r"cdn\d*\.bigcommerce\.com"),
    ("Wix", "store platform", r"static\.wixstatic\.com|wix-code"),
    ("Squarespace", "store platform", r"static1\.squarespace\.com"),
    ("Dukaan", "store platform", r"mydukaan\.io|dukaan"),
    ("Salesforce Commerce", "store platform", r"demandware\.(?:net|static)"),
    ("WordPress", "cms", r"wp-content/|wp-includes/"),
    ("Webflow", "cms", r"webflow\.(?:js|com)|data-wf-page"),
    ("Next.js", "framework", r"__NEXT_DATA__|/_next/static/"),
    ("Nuxt", "framework", r"__NUXT__|/_nuxt/"),
    ("Gatsby", "framework", r"___gatsby"),
    ("React", "framework", r"data-reactroot|react-dom|__REACT"),
    ("Vue", "framework", r"data-v-[0-9a-f]{6,}|vue(?:\.min)?\.js"),
    ("Angular", "framework", r"ng-version=|<app-root"),
    ("Svelte", "framework", r"svelte-[a-z0-9]{5,}"),
    ("Google Analytics", "analytics", r"google-analytics\.com|gtag\(|G-[A-Z0-9]{8,}"),
    ("Google Tag Manager", "analytics", r"googletagmanager\.com/gtm|GTM-[A-Z0-9]{5,}"),
    ("Microsoft Clarity", "analytics", r"clarity\.ms"),
    ("Hotjar", "analytics", r"hotjar\.com|hjSiteSettings"),
    ("Mixpanel", "analytics", r"mixpanel"),
    ("Segment", "analytics", r"cdn\.segment\.com"),
    ("Meta Pixel", "advertising", r"connect\.facebook\.net/[^\"']*fbevents|fbq\("),
    ("Google Ads", "advertising", r"googleadservices\.com|AW-\d{6,}"),
    ("TikTok Pixel", "advertising", r"analytics\.tiktok\.com|ttq\.load"),
    ("Snap Pixel", "advertising", r"sc-static\.net/scevent"),
    ("Pinterest Tag", "advertising", r"pintrk\("),
    ("Criteo", "advertising", r"criteo\.(?:com|net)"),
    ("Razorpay", "payments", r"razorpay"),
    ("Cashfree", "payments", r"cashfree"),
    ("PayU", "payments", r"payu\.in|payumoney"),
    ("Stripe", "payments", r"js\.stripe\.com"),
    ("PayPal", "payments", r"paypal\.com/sdk|paypalobjects"),
    ("GoKwik", "checkout", r"gokwik"),
    ("Shiprocket", "checkout", r"shiprocket"),
    ("Simpl", "payments", r"getsimpl|simpl\.com"),
    ("Klaviyo", "email marketing", r"klaviyo"),
    ("Mailchimp", "email marketing", r"mailchimp|list-manage\.com"),
    ("Omnisend", "email marketing", r"omnisend"),
    ("WebEngage", "email marketing", r"webengage"),
    ("MoEngage", "email marketing", r"moengage"),
    ("CleverTap", "email marketing", r"clevertap"),
    ("Intercom", "chat", r"intercom(?:cdn)?\.(?:io|com)|widget\.intercom"),
    ("Zendesk", "chat", r"zdassets\.com|zendesk"),
    ("Freshchat", "chat", r"freshchat|freshworks"),
    ("Tawk.to", "chat", r"tawk\.to"),
    ("Gorgias", "chat", r"gorgias"),
    ("Interakt / WhatsApp chat", "chat", r"interakt|wati\.io|whatsapp-widget"),
    ("Judge.me", "reviews", r"judge\.me|judgeme"),
    ("Yotpo", "reviews", r"yotpo"),
    ("Loox", "reviews", r"loox\.io"),
    ("Okendo", "reviews", r"okendo"),
    ("Stamped", "reviews", r"stamped\.io"),
    ("Trustpilot", "reviews", r"trustpilot"),
    ("Cloudflare", "hosting", r"cdn-cgi/|cloudflare"),
    ("Vercel", "hosting", r"vercel(?:-insights|\.app)|/_vercel/"),
    ("Algolia", "search", r"algolia"),
    ("Searchanise", "search", r"searchanise"),
    ("Boost Commerce", "search", r"boostcommerce|bc-sf-filter"),
]
TECH_RE = [(name, cat, re.compile(pat, re.I)) for name, cat, pat in TECH]

SOCIAL_HOSTS = {
    "instagram.com": "instagram", "facebook.com": "facebook", "fb.com": "facebook", "twitter.com": "x", "x.com": "x",
    "youtube.com": "youtube", "youtu.be": "youtube", "linkedin.com": "linkedin", "pinterest.com": "pinterest",
    "pinterest.in": "pinterest", "tiktok.com": "tiktok", "threads.net": "threads", "wa.me": "whatsapp",
    "api.whatsapp.com": "whatsapp", "t.me": "telegram", "snapchat.com": "snapchat", "amazon.in": "amazon", "amazon.com": "amazon",
    "flipkart.com": "flipkart", "myntra.com": "myntra", "nykaa.com": "nykaa", "meesho.com": "meesho",
}
SOCIAL_SKIP = re.compile(r"/(sharer|share|intent|dialog|plugins|hashtag|search)\b|[?&](u|url|text)=", re.I)
EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,10}\b")
# Indian mobile and toll-free numbers in visible text; other countries come from tel: links.
PHONE_RE = re.compile(r"(?<![\d/.])(?:\+91[\s-]?|0)?(?:[6-9]\d{4}[\s-]?\d{5}|1800[\s-]?\d{3}[\s-]?\d{4})(?![\d.])")
BAD_EMAIL = re.compile(r"^(abc|test|your|name|email|user|example|xyz)@|\.(png|jpg|jpeg|gif|webp|svg)$|sentry|example\.|wixpress|@2x|domain\.com", re.I)

PRICE_KEYS = ("price", "sale_price", "selling_price", "final_price", "offer_price", "special_price", "mrp", "amount", "price_min")
NAME_KEYS = ("name", "title", "product_name", "productName", "displayName")


@dataclass
class PageContent:
    url: str
    title: str = ""
    description: str = ""
    language: str = ""
    canonical: str = ""
    markdown: str = ""
    metadata: dict[str, str] = field(default_factory=dict)
    headings: list[dict[str, Any]] = field(default_factory=list)
    links_internal: list[str] = field(default_factory=list)
    links_external: list[str] = field(default_factory=list)
    images: list[dict[str, str]] = field(default_factory=list)
    structured: list[dict[str, Any]] = field(default_factory=list)  # JSON-LD objects
    schema_types: list[str] = field(default_factory=list)
    app_state: dict[str, Any] = field(default_factory=dict)  # e.g. {"next": {...}} trimmed
    tech: list[dict[str, str]] = field(default_factory=list)
    socials: dict[str, str] = field(default_factory=dict)
    emails: list[str] = field(default_factory=list)
    phones: list[str] = field(default_factory=list)
    json_products: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ---------- pieces ----------


def _meta(tree: HTMLParser) -> dict[str, str]:
    found: dict[str, str] = {}
    for node in tree.css("meta"):
        a = node.attributes
        key = (a.get("property") or a.get("name") or a.get("itemprop") or "").strip().lower()
        value = (a.get("content") or "").strip()
        if key and value and len(key) < 60 and key not in found:
            found[key] = value[:500]
    return found


def _ld_json(tree: HTMLParser) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for script in tree.css('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.text(strip=True) or "null")
        except json.JSONDecodeError:
            continue
        stack = data if isinstance(data, list) else [data]
        for item in stack:
            if isinstance(item, dict) and "@graph" in item and isinstance(item["@graph"], list):
                items += [g for g in item["@graph"] if isinstance(g, dict)]
            elif isinstance(item, dict):
                items.append(item)
    return items[:80]


def _types(items: list[dict[str, Any]]) -> list[str]:
    seen: list[str] = []
    for item in items:
        kind = item.get("@type")
        for k in kind if isinstance(kind, list) else [kind]:
            if isinstance(k, str) and k not in seen:
                seen.append(k)
    return seen


def _app_state(tree: HTMLParser) -> dict[str, Any]:
    """State that JavaScript apps embed in the page: often the whole product list."""
    state: dict[str, Any] = {}
    nxt = tree.css_first("script#__NEXT_DATA__")
    if nxt:
        try:
            data = json.loads(nxt.text() or "{}")
            state["next"] = (data.get("props") or {}).get("pageProps") or {}
        except json.JSONDecodeError:
            pass
    for script in tree.css('script[type="application/json"]'):
        sid = script.attributes.get("id") or script.attributes.get("data-target") or ""
        if not sid or sid == "__NEXT_DATA__" or len(state) > 8:
            continue
        text = script.text() or ""
        if 20 < len(text) < 300_000:
            try:
                state[sid[:60]] = json.loads(text)
            except json.JSONDecodeError:
                pass
    return state


def _real_phone(value: str) -> bool:
    digits = re.sub(r"\D", "", value)
    return 8 <= len(digits) <= 15 and len(set(digits[-10:])) > 2  # drops 9999999998-style placeholders


def detect_tech(html: str) -> list[dict[str, str]]:
    return [{"name": n, "category": c} for n, c, rx in TECH_RE if rx.search(html)]


def _socials(links: list[str], site: str) -> dict[str, str]:
    found: dict[str, str] = {}
    for link in links:
        parts = urlsplit(link)
        host = (parts.hostname or "").lower().removeprefix("www.").removeprefix("m.")
        name = SOCIAL_HOSTS.get(host)
        if not name or name in found or SOCIAL_SKIP.search(link) or site_key(link) == site_key(site):
            continue
        if parts.path.strip("/") or name == "whatsapp":
            found[name] = link
    return found


def _clean_tree(tree: HTMLParser) -> None:
    for node in tree.css(NOISE):
        node.decompose()
    for node in tree.css("[class], [id]"):
        marker = f"{node.attributes.get('class') or ''} {node.attributes.get('id') or ''}"
        if NOISE_HINTS.search(marker) and node.tag not in ("html", "body", "main"):
            node.decompose()


def to_markdown(html: str, base_url: str, main_only: bool = True) -> str:
    tree = HTMLParser(html)
    if main_only:
        _clean_tree(tree)
        candidates = [tree.css_first(s) for s in ("main", "[role=main]", "article")]
        # Some sites wrap only a banner in <main>; then the whole page is the content.
        root = next((c for c in candidates if c is not None and len(c.text(strip=True)) >= 200), tree.body)
    else:
        for node in tree.css("script, style, noscript, svg, template"):
            node.decompose()
        root = tree.body
    if root is None:
        return ""
    for a in root.css("a[href]"):
        href = a.attributes.get("href") or ""
        if href and not href.startswith(("#", "javascript:", "mailto:", "tel:")):
            a.attrs["href"] = urljoin(base_url, href)
    md = markdownify(root.html or "", heading_style="ATX", bullets="-", strip=["img"])
    md = re.sub(r"\[\s*\]\([^)]*\)", "", md)  # empty links left by icons
    md = re.sub(r"[ \t]+\n", "\n", md)
    md = re.sub(r"\n{3,}", "\n\n", md)
    return md.strip()[:MAX_MARKDOWN]


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        m = re.fullmatch(r"\s*(?:₹|rs\.?|inr|\$|€|£)?\s*([\d,]+(?:\.\d+)?)\s*", value, re.I)
        if m:
            try:
                return float(m.group(1).replace(",", ""))
            except ValueError:
                return None
    if isinstance(value, dict):
        for k in ("amount", "value", "price"):
            if k in value:
                return _number(value[k])
    return None


def products_in_json(data: Any, source: str, limit: int = 150) -> list[dict[str, Any]]:
    """Find things shaped like products (a name and a price) anywhere in a JSON payload."""
    found: list[dict[str, Any]] = []
    seen: set[tuple[str, float]] = set()

    def walk(node: Any, depth: int) -> None:
        if len(found) >= limit or depth > 12:
            return
        if isinstance(node, list):
            for item in node[:400]:
                walk(item, depth + 1)
        elif isinstance(node, dict):
            name = next((node[k] for k in NAME_KEYS if isinstance(node.get(k), str) and 2 < len(node[k]) < 160), None)
            price = next((p for k in PRICE_KEYS if (p := _number(node.get(k))) is not None), None)
            if name and price is not None and 0 < price < 10_000_000 and (name, price) not in seen:
                seen.add((name, price))
                was = next((p for k in ("compare_at_price", "mrp", "original_price", "list_price", "regular_price") if (p := _number(node.get(k))) is not None), None)
                found.append({"name": name.strip(), "price": price, "was": was if was and was > price else None, "source": source})
            for value in node.values():
                if isinstance(value, (dict, list)):
                    walk(value, depth + 1)

    walk(data, 0)
    return found


# ---------- whole page ----------


def read_content(url: str, html: str, json_payloads: list[dict[str, Any]] | None = None) -> PageContent:
    tree = HTMLParser(html)
    meta = _meta(tree)
    title_node = tree.css_first("title")
    html_node = tree.css_first("html")
    canonical = tree.css_first('link[rel="canonical"]')

    links_in: list[str] = []
    links_out: list[str] = []
    for node in tree.css("a[href]"):
        link = clean_link(url, node.attributes.get("href") or "")
        if not link:
            continue
        target = links_in if site_key(link) == site_key(url) else links_out
        if link not in target:
            target.append(link)
    raw_out = [urljoin(url, n.attributes.get("href") or "") for n in tree.css("a[href]")]

    images = []
    for img in tree.css("img"):
        src = img.attributes.get("src") or img.attributes.get("data-src") or ""
        if src and not src.startswith("data:") and len(images) < 60:
            images.append({"src": urljoin(url, src), "alt": (img.attributes.get("alt") or "").strip()[:200]})

    headings = []
    for node in tree.css("h1, h2, h3"):
        text = " ".join(node.text(strip=True).split())
        if text and len(headings) < 80:
            headings.append({"level": int(node.tag[1]), "text": text[:200]})

    structured = _ld_json(tree)
    app_state = _app_state(tree)
    page_text = tree.body.text(separator=" ") if tree.body else ""

    emails = sorted({e for e in EMAIL_RE.findall(html) if not BAD_EMAIL.search(e)})[:10]
    tel_links = [re.sub(r"(?i)^(tel:)+|\s+", "", n.attributes.get("href") or "") for n in tree.css('a[href^="tel:"]')]
    phones = [p for p in dict.fromkeys(p.strip() for p in tel_links + PHONE_RE.findall(page_text)) if _real_phone(p)][:10]

    json_products: list[dict[str, Any]] = []
    for payload in json_payloads or []:
        json_products += products_in_json(payload.get("data"), payload.get("url", url))
    for key, state in app_state.items():
        json_products += products_in_json(state, f"{url} (embedded {key} data)")

    return PageContent(
        url=url,
        title=(title_node.text(strip=True) if title_node else meta.get("og:title", ""))[:300],
        description=(meta.get("description") or meta.get("og:description") or "")[:500],
        language=(html_node.attributes.get("lang") or "") if html_node else "",
        canonical=(canonical.attributes.get("href") or "") if canonical else "",
        markdown=to_markdown(html, url),
        metadata={k: v for k, v in meta.items() if k.startswith(("og:", "twitter:", "product:", "keywords", "robots", "theme-color", "author"))},
        headings=headings,
        links_internal=links_in[:300],
        links_external=links_out[:150],
        images=images,
        structured=structured,
        schema_types=_types(structured),
        app_state={k: _trim_json(v) for k, v in app_state.items()},
        tech=detect_tech(html),
        socials=_socials(raw_out, url),
        emails=emails,
        phones=phones,
        json_products=json_products[:200],
    )


def _trim_json(value: Any, budget: int = 20_000) -> Any:
    """Keep stored app state small; it is for reference, the products are pulled out already."""
    text = json.dumps(value, default=str)
    return value if len(text) <= budget else {"_cut": True, "preview": text[:budget]}


def looks_js_built(html: str, text_length: int) -> bool:
    """True when the downloaded HTML is an empty shell that JavaScript fills in later."""
    if text_length < 500:
        return True
    lower = html[:200_000].lower()
    shells = ('<div id="root"></div>', '<div id="app"></div>', '<div id="__next"></div>', "<app-root></app-root>", "you need to enable javascript", "please enable javascript")
    return text_length < 2000 and any(s in lower for s in shells)


# ---------- whole site ----------


def site_intel(contents: list[PageContent], rendered: set[str] | None = None) -> dict[str, Any]:
    """Merge what every page showed into one picture of the business behind the site."""
    tech: dict[str, str] = {}
    socials: dict[str, str] = {}
    emails: list[str] = []
    phones: list[str] = []
    schema: list[str] = []
    languages: list[str] = []
    for c in contents:
        for t in c.tech:
            tech.setdefault(t["name"], t["category"])
        for name, link in c.socials.items():
            socials.setdefault(name, link)
        emails += [e for e in c.emails if e not in emails]
        phones += [p for p in c.phones if p not in phones]
        schema += [s for s in c.schema_types if s not in schema]
        if c.language and c.language not in languages:
            languages.append(c.language)
    by_category: dict[str, list[str]] = {}
    for name, category in tech.items():
        by_category.setdefault(category, []).append(name)
    return {
        "tech": by_category,
        "socials": socials,
        "emails": emails[:8],
        "phones": phones[:8],
        "schema_types": schema[:20],
        "languages": languages,
        "pages": [{"url": c.url, "title": c.title, "rendered": c.url in (rendered or set()), "headings": [h["text"] for h in c.headings if h["level"] <= 2][:8]} for c in contents],
    }


def model_text(markdown: str) -> str:
    """Markdown without link addresses and images: the words a model should read."""
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", markdown)
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def intel_summary(intel: dict[str, Any]) -> str:
    """A few plain lines about the business's tools and channels, for the model's prompt."""
    lines = [f"{category.capitalize()}: {', '.join(names)}" for category, names in intel["tech"].items()]
    if intel["socials"]:
        lines.append("Social media accounts (not products): " + ", ".join(intel["socials"]))
    return "\n".join(lines)
