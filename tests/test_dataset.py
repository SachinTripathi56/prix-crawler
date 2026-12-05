import asyncio
import json
from datetime import UTC, datetime

from prix_crawler.dataset import collect
from prix_crawler.reader import FetchedPage, SiteResult


class FakeReader:
    async def read_site(self, site: str) -> SiteResult:
        if "broken" in site:
            raise RuntimeError("unreachable")
        html = "<main>Runner ₹1,999. Mail care@shop.example</main>"
        return SiteResult(site=site, pages=[FetchedPage(site + "/", 200, html, datetime.now(UTC))])


def test_collect_writes_one_line_per_page_without_contacts_and_resumes(tmp_path) -> None:
    out = tmp_path / "data.jsonl"
    first = asyncio.run(collect(["shop.example", "broken.example"], out, reader=FakeReader()))
    assert first == {"sites": 1, "pages": 1, "failed": 1, "skipped": 0}
    rows = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    assert [r["type"] for r in rows] == ["page", "site"]
    assert rows[0]["facts"] and "emails" not in rows[0] and "emails" not in rows[1]["intel"]
    again = asyncio.run(collect(["shop.example"], out, reader=FakeReader()))
    assert again["skipped"] == 1 and len(out.read_text(encoding="utf-8").splitlines()) == 2
