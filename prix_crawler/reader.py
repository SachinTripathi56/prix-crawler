"""Polite website reader.

Reads the handful of pages per site that matter for a competitor analysis
(pricing, products, offers, shipping and returns, about, FAQ): obeys robots.txt,
waits between requests, caps page size, accepts HTML only, and re-checks every redirect.

Candidate pages come from the home page's links and the site's sitemap, so stores
whose menus are built by JavaScript still show their pricing and policy pages.
A page is opened in a real browser (see browser.py) when its HTML is an empty
JavaScript shell or the site refuses plain downloads."""

import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from urllib.robotparser import RobotFileParser

import httpx
from selectolax.lexbor import LexborHTMLParser as HTMLParser

from .browser import BrowserRenderer, BrowserUnavailable
from .content import looks_js_built
from .urls import UnsafeAddress, check_public, clean_link, resolve, same_site, site_key

# Pages that usually hold what a competitor analysis needs, best first.
PAGE_HINTS: list[tuple[int, tuple[str, ...]]] = [
    (10, ("pricing", "price", "plans")),
    (9, ("collections", "collection", "shop", "products", "product", "catalog", "store")),
    (8, ("bestseller", "best-seller", "new-arrival", "sale", "offers", "deals")),
    (7, ("shipping", "delivery", "returns", "return", "refund", "exchange")),
    (6, ("about", "our-story", "story", "why")),
    (5, ("faq", "help", "reviews", "testimonials")),
]
SKIP = ("login", "account", "cart", "checkout", "wishlist", "privacy", "terms", "cookie", "blog/page", "careers", "search", "/cdn-cgi/")
log = logging.getLogger(__name__)
LOCALE_RE = re.compile(r"^[a-z]{2}(?:[-_][a-z]{2})?$")
LOC_RE =re.compile(r"<loc>\s*(?:<!\[CDATA\[)?\s*([^<\]\s]+)", re.I)
MAX_SITEMAP_URLS = 3000
SKIP_FILES = (".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg", ".pdf", ".zip", ".mp4", ".css", ".js", ".xml", ".json")


@dataclass
class FetchedPage:
    url: str
    status_code: int
    html: str
    fetched_at: datetime
    rendered: bool = False  # opened in the browser because the plain HTML was a JavaScript shell
    json_payloads: list[dict] = field(default_factory=list)  # JSON the page loaded while rendering


@dataclass
class SiteResult:
    site: str
    pages: list[FetchedPage] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    catalog: list[dict] = field(default_factory=list)
    catalog_url: str | None = None
    sitemap_urls: int = 0
    notes: list[str] = field(default_factory=list)


def origin(url: str) -> str:
    """'https://www.store.com/a/b' -> 'https://www.store.com'"""
    scheme, _, rest = url.partition("://")
    return f"{scheme}://{rest.split('/', 1)[0]}"


def sitemap_order(urls: list[str]) -> list[str]:
    """Pages and collections tell us more than thousands of single products, so open those sitemaps first."""
    def rank(u: str) -> int:
        lower = u.lower()
        if any(w in lower for w in ("page", "collection", "categor", "polic", "static")):
            return 0
        return 2 if "product" in lower else 1
    return sorted(dict.fromkeys(urls), key=rank)


def score_link(url: str) -> int:
    lower = url.lower()
    if lower.endswith(SKIP_FILES) or any(s in lower for s in SKIP):
        return -1
    path = lower.split("://", 1)[-1].split("/", 1)[-1]
    segments = [s for s in re.split(r"[/?]", path) if s]
    if segments and LOCALE_RE.match(segments[0]):
        return -1  # /en-my/... copies of pages we already read
    # Long product names ("...-offers-an-urban-look") are not offers or about pages,
    # so only short segments count.
    short = "/".join(s for s in segments if s.count("-") <= 3)
    best = 0
    for score, words in PAGE_HINTS:
        if any(w in short for w in words):
            best = max(best, score)
    depth = path.strip("/").count("/")
    return best * 10 - depth if best else -1


def pick_links(base_url: str, html: str, site: str, limit: int, extra: list[str] | None = None) -> list[str]:
    """Best links first, but take one of each kind of page before a second of any kind,
    so a store with twenty collection pages still gives us its returns and about pages.
    Links on the page come first; `extra` (sitemap addresses) fills the kinds it lacks."""
    candidates = [clean_link(base_url, node.attributes.get("href") or "") for node in HTMLParser(html).css("a[href]")]
    candidates += [clean_link(base_url, u) for u in extra or []]
    seen: dict[str, int] = {}
    for link in candidates:
        if not link or not same_site(link, site) or link in seen:
            continue
        score = score_link(link)
        if score > 0:
            seen[link] = score
    groups: dict[int, list[str]] = {}
    for url, score in sorted(seen.items(), key=lambda kv: (-kv[1], len(kv[0]))):
        groups.setdefault(-(-score // 10), []).append(url)  # kind = hint score; depth only orders within it
    picked: list[str] = []
    while len(picked) < limit and any(groups.values()):
        for kind in sorted(groups, reverse=True):
            if groups[kind] and len(picked) < limit:
                picked.append(groups[kind].pop(0))
    return picked


class SiteReader:
    def __init__(
        self,
        *,
        user_agent: str,
        pages_per_site: int = 8,
        delay_seconds: float = 1.0,
        timeout_seconds: float = 15.0,
        max_bytes: int = 2_000_000,
        transport: httpx.AsyncBaseTransport | None = None,
        resolver=resolve,
        renderer: BrowserRenderer | None = None,
        render_mode: str = "auto",  # auto: only when needed; always; never
    ) -> None:
        self.user_agent = user_agent
        self.pages_per_site = pages_per_site
        self.delay = delay_seconds
        self.max_bytes = max_bytes
        self.resolver = resolver
        self.renderer = renderer
        self.render_mode = render_mode if renderer is not None else "never"
        self._browser_failed = False
        self.client = httpx.AsyncClient(
            headers={"User-Agent": user_agent, "Accept": "text/html,application/xhtml+xml"},
            timeout=timeout_seconds,
            follow_redirects=False,
            transport=transport,
        )
        self._last_request: dict[str, float] = {}

    async def close(self) -> None:
        await self.client.aclose()

    async def _wait_turn(self, url: str) -> None:
        host = site_key(url)
        wait = self._last_request.get(host, 0) + self.delay - time.monotonic()
        if wait > 0:
            await asyncio.sleep(wait)
        self._last_request[host] = time.monotonic()

    async def _get(self, url: str, *, html_only: bool = True) -> tuple[int, str, str]:
        """GET with redirects followed by hand, each hop checked. Returns (status, final_url, body)."""
        current = url
        for _ in range(6):
            await asyncio.to_thread(check_public, current, self.resolver)
            await self._wait_turn(current)
            async with self.client.stream("GET", current) as response:
                if response.is_redirect:
                    location = response.headers.get("location")
                    nxt = clean_link(current, location) if location else None
                    if not nxt:
                        return response.status_code, current, ""
                    current = nxt
                    continue
                kind = response.headers.get("content-type", "")
                if html_only and "html" not in kind:
                    return response.status_code, current, ""
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > self.max_bytes:
                        break
                return response.status_code, current, bytes(body[: self.max_bytes]).decode(response.encoding or "utf-8", "replace")
        raise UnsafeAddress(f"{url} redirects too many times.")

    async def _robots(self, site: str) -> RobotFileParser:
        robots = RobotFileParser()
        try:
            status, _, body = await self._get(f"{site}/robots.txt", html_only=False)
        except (httpx.HTTPError, UnsafeAddress):
            status, body = 0, ""
        if status == 200:
            robots.parse(body.splitlines())
        elif status in (401, 403):
            robots.disallow_all = True
        else:
            robots.allow_all = True
        return robots

    def _wants_browser(self, status: int, html: str) -> bool:
        if self.render_mode == "never" or self._browser_failed:
            return False
        if self.render_mode == "always" or status in (401, 403, 429, 503) or not html:
            return True
        tree = HTMLParser(html)
        for node in tree.css("script, style, noscript, template"):
            node.decompose()
        return looks_js_built(html, len(tree.body.text(strip=True)) if tree.body else 0)

    async def fetch_page(self, url: str) -> FetchedPage:
        """Download a page; open it in the browser instead when that is the only way to read it."""
        status, final, body = 0, url, ""
        try:
            status, final, body = await self._get(url)
        except httpx.HTTPError:
            if self.render_mode == "never" or self._browser_failed:
                raise
        if not self._wants_browser(status, body):
            return FetchedPage(final, status, body, datetime.now(UTC))
        assert self.renderer is not None
        await self._wait_turn(url)
        try:
            page = await self.renderer.render(final)  # after any plain redirects, already checked
        except BrowserUnavailable:
            self._browser_failed = True  # fall back to plain HTML for the rest of this reader
            if body:
                return FetchedPage(final, status, body, datetime.now(UTC))
            raise
        except UnsafeAddress:
            raise
        except Exception as error:  # noqa: BLE001 - a page that will not render still has its plain HTML
            log.warning("Could not render %s: %r", url, error)
            if body:
                return FetchedPage(final, status, body, datetime.now(UTC))
            raise
        return FetchedPage(page.url, page.status_code, page.html, page.fetched_at, rendered=True, json_payloads=page.json_payloads)

    async def sitemap_links(self, site: str, robots: RobotFileParser) -> list[str]:
        """Page addresses from the site's sitemaps (robots.txt entries, then /sitemap.xml).
        Index files are followed, pages and collections first, and no one file fills the list."""
        queue = sitemap_order(list(robots.site_maps() or [])) or [f"{site}/sitemap.xml"]
        found: list[str] = []
        opened = 0
        while queue and opened < 6 and len(found) < MAX_SITEMAP_URLS:
            url = queue.pop(0)
            if not same_site(url, site) or not robots.can_fetch(self.user_agent, url):
                continue
            opened += 1
            try:
                code, _, body = await self._get(url, html_only=False)
            except (httpx.HTTPError, UnsafeAddress):
                continue
            if code != 200 or not body:
                continue
            if not body.lstrip().startswith("<"):
                continue  # compressed (.gz) or not a sitemap at all
            locs = LOC_RE.findall(body)
            if "<sitemapindex" in body[:2000].lower():
                queue = sitemap_order(queue + [u.strip() for u in locs[:20]])
            else:
                found += [u.strip() for u in locs[: MAX_SITEMAP_URLS // 3]]
        return found[:MAX_SITEMAP_URLS]

    async def read_site(self, site: str) -> SiteResult:
        result = SiteResult(site=site)
        robots = await self._robots(site)
        try:
            home_page = await self.fetch_page(site + "/")
        except httpx.HTTPError as error:
            raise UnsafeAddress(f"{site_key(site)} could not be reached ({type(error).__name__}).") from error
        status, home_url, home = home_page.status_code, home_page.url, home_page.html
        if status != 200 or not home:
            raise UnsafeAddress(f"{site_key(site)} did not return a readable page (status {status}).")
        if not same_site(home_url, site):
            raise UnsafeAddress(f"{site_key(site)} sends visitors to a different website, {site_key(home_url)}.")
        result.pages.append(home_page)

        # store.com often lives at www.store.com: its robots.txt and sitemap are there.
        home_origin = origin(home_url)
        if home_origin != origin(site + "/"):
            robots = await self._robots(home_origin)
        if self.pages_per_site <= 1:  # a quick look: home page and product list only
            await self._read_shopify_catalog(home_url, robots, result)
            return result
        sitemap = await self.sitemap_links(home_origin, robots)
        result.sitemap_urls = len(sitemap)
        for link in pick_links(home_url, home, site, self.pages_per_site * 2, extra=sitemap):
            if len(result.pages) >= self.pages_per_site:
                break
            if not robots.can_fetch(self.user_agent, link):
                result.skipped.append(f"{link} (blocked by robots.txt)")
                continue
            try:
                page = await self.fetch_page(link)
            except (httpx.HTTPError, UnsafeAddress, BrowserUnavailable) as error:
                result.skipped.append(f"{link} ({type(error).__name__})")
                continue
            if page.status_code == 200 and page.html and same_site(page.url, site) and all(p.url != page.url for p in result.pages):
                result.pages.append(page)
            else:
                result.skipped.append(f"{link} (status {page.status_code}, or already read)")
        if self._browser_failed:
            result.notes.append("The browser for JavaScript pages could not start, so some pages were read as plain HTML. Run: uv run playwright install chromium")

        await self._read_shopify_catalog(home_url, robots, result)
        return result

    async def _read_shopify_catalog(self, home_url: str, robots: RobotFileParser, result: SiteResult) -> None:
        """Shopify stores publish their product list as JSON. Read one page of it when allowed."""
        origin = home_url.split("/", 3)
        url = f"{origin[0]}//{origin[2]}/products.json?limit=250"
        if not robots.can_fetch(self.user_agent, url):
            result.skipped.append(f"{url} (blocked by robots.txt)")
            return
        try:
            code, final, body = await self._get(url, html_only=False)
            data = json.loads(body) if code == 200 and body.lstrip().startswith("{") else {}
        except (httpx.HTTPError, UnsafeAddress, json.JSONDecodeError):
            return
        products = data.get("products") if isinstance(data, dict) else None
        if isinstance(products, list) and products and same_site(final, result.site):
            result.catalog = [p for p in products if isinstance(p, dict)]
            result.catalog_url = url
