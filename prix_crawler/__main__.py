"""Run the reader from a terminal, without the API.

    prix-crawler scrape https://store.com/pages/shipping
    prix-crawler map store.com
    prix-crawler site store.com      # the 8 pages an analysis reads, with everything pulled out
    prix-crawler collect sites.txt --out data.jsonl   # many sites, one JSON line per page

Add --render always to force the browser, or --render never for plain HTML only.
Output is JSON on stdout."""

import argparse
import asyncio
import json
import sys

from . import tools
from .browser import close_shared
from .dataset import collect
from .content import site_intel
from .extract import extract_page, summarise_site
from .urls import normalise_site


async def read_whole_site(site: str, render: str) -> dict:
    reader = tools.make_reader(render)
    try:
        result = await reader.read_site(site)
    finally:
        await reader.close()
    pages = [extract_page(p.url, p.html, p.json_payloads) for p in result.pages]
    return {
        "site": site,
        "intel": site_intel([p.content for p in pages if p.content], {p.url for p in result.pages if p.rendered}),
        "summary": summarise_site(pages),
        "pages": [{"url": p.url, "title": p.title, "markdown": p.content.markdown if p.content else "", "facts": p.facts_dict()} for p in pages],
        "skipped": result.skipped,
        "notes": result.notes,
    }


def main() -> None:
    parser = argparse.ArgumentParser(prog="prix-crawler")
    parser.add_argument("command", choices=["scrape", "map", "site", "collect"])
    parser.add_argument("target")
    parser.add_argument("--render", choices=["auto", "always", "never"], default="auto")
    parser.add_argument("--screenshot", action="store_true")
    parser.add_argument("--out", default="data.jsonl", help="collect: file to append to")
    parser.add_argument("--pages", type=int, default=8, help="collect: pages per site")
    parser.add_argument("--contacts", action="store_true", help="collect: keep emails and phone numbers")
    args = parser.parse_args()
    target = args.target if "://" in args.target else "https://" + args.target
    try:
        if args.command == "collect":
            with open(args.target, encoding="utf-8-sig") as f:
                sites = [line.strip() for line in f if line.strip() and not line.startswith("#")]
            out = asyncio.run(collect(sites, args.out, render=args.render, pages=args.pages, contacts=args.contacts, log=lambda m: print(m, file=sys.stderr)))
        elif args.command == "scrape":
            out = asyncio.run(tools.scrape(target, render=args.render, screenshot=args.screenshot))
        elif args.command == "map":
            out = asyncio.run(tools.site_map(normalise_site(target), render=args.render))
        else:
            out = asyncio.run(read_whole_site(normalise_site(target), args.render))
    finally:
        close_shared()
    sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(out, indent=2, ensure_ascii=False, default=str))


if __name__ == "__main__":
    main()
