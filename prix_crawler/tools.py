"""Single-page and site-map tools, like Firecrawl's /scrape and /map, run on our own reader.

scrape: one page -> markdown, metadata, links, images, structured data, tech stack,
        contacts, products, and the price/offer/policy facts with their source quotes.
map:    every page address we can find for a site (sitemaps + home page links),
        with the ones most useful for competitor analysis first.
Both obey robots.txt and the same public-address checks as the analysis."""

import asyncio
import base64
from typing import Any

from .browser import shared_renderer
from .config import get_config
from .extract import extract_page
from .reader import SiteReader, origin, pick_links, score_link
from .urls import UnsafeAddress, clean_link, same_site, site_key


def make_reader(render: str, pages: int = 8) -> SiteReader:
    s = get_config()
    renderer = shared_renderer(s.crawler_user_agent, s.browser_timeout_seconds) if render != "never" else None
    return SiteReader(
        user_agent=s.crawler_user_agent,
        pages_per_site=pages,
        delay_seconds=s.crawler_delay_seconds,
        timeout_seconds=s.crawler_timeout_seconds,
        max_bytes=s.crawler_max_bytes,
        renderer=renderer,
        render_mode=render,
    )


async def scrape(url: str, *, render: str = "auto", screenshot: bool = False, reader: SiteReader | None = None) -> dict[str, Any]:
    own = reader is None
    reader = reader or make_reader(render)
    try:
        robots = await reader._robots(origin(url))
        if not robots.can_fetch(reader.user_agent, url):
            raise UnsafeAddress(f"{site_key(url)} asks robots not to read this page (robots.txt).")
        shot = None
        if screenshot and reader.renderer is not None:
            rendered = await reader.renderer.render(url, screenshot=True)
            page_url, status, html, payloads, was_rendered = rendered.url, rendered.status_code, rendered.html, rendered.json_payloads, True
            shot = base64.b64encode(rendered.screenshot).decode() if rendered.screenshot else None
        else:
            page = await reader.fetch_page(url)
            page_url, status, html, payloads, was_rendered = page.url, page.status_code, page.html, page.json_payloads, page.rendered
    finally:
        if own:
            await reader.close()
    data = await asyncio.to_thread(extract_page, page_url, html, payloads)
    content = data.content.to_dict() if data.content else {}
    return {
        "url": page_url,
        "status_code": status,
        "rendered": was_rendered,
        **content,
        "text": data.text,
        "facts": data.facts_dict(),
        "screenshot_jpeg_base64": shot,
    }


async def site_map(site: str, *, limit: int = 500, render: str = "auto", reader: SiteReader | None = None) -> dict[str, Any]:
    own = reader is None
    reader = reader or make_reader(render)
    try:
        home = await reader.fetch_page(site + "/")
        robots = await reader._robots(origin(home.url))
        sitemap = await reader.sitemap_links(origin(home.url), robots)
    finally:
        if own:
            await reader.close()
    from selectolax.lexbor import LexborHTMLParser

    links = [clean_link(home.url, n.attributes.get("href") or "") for n in LexborHTMLParser(home.html).css("a[href]")] if home.html else []
    urls: list[str] = []
    for link in [home.url, *links, *(clean_link(site, u) for u in sitemap)]:
        if link and same_site(link, site) and link not in urls:
            urls.append(link)
    best = pick_links(home.url, home.html or "", site, 12, extra=sitemap) if home.html else []
    return {
        "site": site,
        "from_sitemap": len(sitemap),
        "total": len(urls),
        "best_for_analysis": best,
        "urls": [{"url": u, "score": score_link(u), "allowed": robots.can_fetch(reader.user_agent, u)} for u in urls[:limit]],
    }
