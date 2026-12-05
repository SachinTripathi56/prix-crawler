# prix-crawler

Our own website reader: opens JavaScript pages in headless Chrome, and returns markdown, metadata, structured data, tech stack, products, prices, offers and policies with source quotes. No paid service and no AI model inside.

## Install (Python 3.12 or newer)

From a clone of this repository:

```
pip install .
playwright install chromium
```

On Linux use `playwright install --with-deps chromium`. For tests: `pip install . pytest`, then `pytest`.

## Collect data

Put one website per line in `sites.txt`, then:

```
prix-crawler collect sites.txt --out data.jsonl
```

- Reads up to 8 useful pages per site (`--pages` changes this), 3 sites at a time.
- Appends to the file. Run it again after a stop and finished sites are skipped.
- Emails and phone numbers are left out. `--contacts` keeps them; only do that with a lawful reason.

Each line is JSON:

| `type` | Main fields |
| --- | --- |
| `page` | site, url, title, description, markdown, text, facts (each with a source quote), headings, links_internal, links_external, images, structured (JSON-LD), schema_types, tech, socials, json_products, rendered, fetched_at |
| `site` | site, intel (tools by category, social profiles, pages), summary (prices, discount, shipping, returns), catalog (Shopify product list), skipped |

A site's `page` lines come before its `site` line.

## Other commands

```
prix-crawler scrape https://store.com/pages/shipping
prix-crawler map store.com
prix-crawler site store.com
```

## Use from Python

```python
import asyncio
from prix_crawler import collect, scrape, close_shared

async def main():
    page = await scrape("https://store.com")
    print(page["markdown"][:500], page["tech"])
    await collect(["store.com", "other.in"], "data.jsonl")

try:
    asyncio.run(main())
finally:
    close_shared()
```

## From another language

In the Prix AI application, run its API and call `POST /scrape {"url": ...}` or `POST /map {"website": ...}`. The API has no login yet, so keep it on your own machine or private network.

## Settings

Environment variables or a `.env` file in the working folder: `CRAWLER_USER_AGENT`, `CRAWLER_DELAY_SECONDS` (1.0), `CRAWLER_TIMEOUT_SECONDS` (15), `CRAWLER_RENDER` (auto, always, never), `BROWSER_TIMEOUT_SECONDS` (30). Set your own user agent with a real contact before large runs.

## Rules it follows

It obeys robots.txt, waits between requests to a site, and refuses private network addresses. Keep it that way. Check a site's terms and the copyright position before training on its text.

## Known limits

- Extraction patterns are tuned for Indian online stores. Check samples before trusting a field.
- Some sites block most pages through robots.txt, so little is collected.
- Browser-read sites take about 45 to 90 seconds each.
- It reads selected pages per site, not the whole site.
