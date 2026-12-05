"""Collect training data from a list of sites, one JSON line per page.

Contact details (emails, phone numbers) are left out unless asked for: they can be
personal data and a model does not need them to compare businesses."""

import asyncio
import json
from pathlib import Path
from typing import Any

from .content import site_intel
from .extract import extract_page, summarise_site
from .reader import SiteReader
from .tools import make_reader
from .urls import normalise_site, site_key

CONTACT_FIELDS = ("emails", "phones")


def records(site: str, result, contacts: bool) -> list[dict[str, Any]]:
    pages = [extract_page(p.url, p.html, p.json_payloads) for p in result.pages]
    intel = site_intel([p.content for p in pages if p.content], {p.url for p in result.pages if p.rendered})
    summary = summarise_site(pages)
    if not contacts:
        for key in CONTACT_FIELDS:
            intel.pop(key, None)
    out = [{"type": "site", "site": site_key(site), "intel": intel, "summary": summary, "skipped": result.skipped, "catalog": result.catalog}]
    for fetched, page in zip(result.pages, pages):
        content = page.content.to_dict() if page.content else {}
        content.pop("app_state", None)
        if not contacts:
            for key in CONTACT_FIELDS:
                content.pop(key, None)
        out.append({"type": "page", "site": site_key(site), **content, "url": page.url, "text": page.text, "facts": page.facts_dict(), "rendered": fetched.rendered, "fetched_at": fetched.fetched_at.isoformat()})
    return out


async def collect(sites: list[str], out: str | Path, *, render: str = "auto", pages: int = 8, contacts: bool = False, concurrency: int = 3, reader: SiteReader | None = None, log=lambda message: None) -> dict[str, int]:
    """Read each site and append its records to `out`. Sites already in the file are skipped,
    so a stopped run can be started again."""
    path = Path(out)
    done: set[str] = set()
    if path.exists():
        with path.open(encoding="utf-8") as lines:
            for line in lines:
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if row.get("type") == "site":
                    done.add(row["site"])
    path.parent.mkdir(parents=True, exist_ok=True)
    counts = {"sites": 0, "pages": 0, "failed": 0, "skipped": 0}
    own = reader is None
    reader = reader or make_reader(render, pages)
    gate = asyncio.Semaphore(concurrency)
    write = asyncio.Lock()

    async def one(raw: str) -> None:
        async with gate:
            try:
                site = normalise_site(raw)
                if site_key(site) in done:
                    counts["skipped"] += 1
                    return
                done.add(site_key(site))
                result = await reader.read_site(site)
                rows = await asyncio.to_thread(records, site, result, contacts)
            except Exception as error:  # noqa: BLE001 - one bad site must not end the run
                counts["failed"] += 1
                log(f"failed {raw}: {error}")
                return
        async with write:
            with path.open("a", encoding="utf-8") as f:
                # The site record goes last: it marks the site as complete.
                for row in rows[1:] + rows[:1]:
                    f.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
        counts["sites"] += 1
        counts["pages"] += len(rows) - 1
        log(f"read {raw}: {len(rows) - 1} pages")

    try:
        await asyncio.gather(*(one(s) for s in sites))
    finally:
        if own:
            await reader.close()
    return counts
