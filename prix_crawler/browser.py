"""Read pages the way a visitor sees them, in a real (headless) Chrome.

Many stores build their pages with JavaScript, so the plain HTML we download has
almost nothing in it. This opens the page in Chromium, waits for it to settle,
scrolls to load lazy content, and returns the finished HTML plus any JSON the page
loaded from its own servers (product lists, prices and the like often arrive that way).

Safety: every request the browser makes, including each redirect hop, is checked
against the same public-address rule as the plain reader, so a page cannot point the
browser at our own machine or network. Images, fonts and video are never downloaded.

Playwright needs its own event loop (on Windows, a Proactor loop), so the browser lives
on one background thread and pages are handed to it from any loop."""

import asyncio
import json
import logging
import sys
import threading
from concurrent.futures import Future
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from .urls import UnsafeAddress, check_public, resolve, site_key

log = logging.getLogger(__name__)

BLOCKED_TYPES = {"image", "media", "font", "texttrack", "eventsource", "websocket", "manifest", "other"}
# Trackers and ad networks add load time and nothing we read. Their script tags stay in
# the HTML, so the tech-stack check still sees them.
BLOCKED_HOSTS = (
    "google-analytics.com", "googletagmanager.com", "doubleclick.net", "facebook.net", "connect.facebook.net",
    "hotjar.com", "clarity.ms", "segment.io", "mixpanel.com", "tiktok.com", "snapchat.com", "pinterest.com",
    "bing.com", "criteo.com", "taboola.com", "outbrain.com", "youtube.com", "vimeo.com",
)
MAX_JSON_BYTES = 400_000
MAX_JSON_PAYLOADS = 25
MAX_REQUESTS = 400

# Scroll down in steps so lazy sections and "infinite" product grids load.
SCROLL_JS = """
async (steps) => {
  for (let i = 0; i < steps; i++) {
    window.scrollBy(0, Math.max(600, window.innerHeight));
    await new Promise(r => setTimeout(r, 350));
    if (window.innerHeight + window.scrollY >= document.body.scrollHeight - 5) break;
  }
  window.scrollTo(0, 0);
}
"""


@dataclass
class RenderedPage:
    url: str
    status_code: int
    html: str
    fetched_at: datetime
    json_payloads: list[dict[str, Any]] = field(default_factory=list)  # {"url": ..., "data": ...}
    screenshot: bytes | None = None


class BrowserUnavailable(RuntimeError):
    """Chromium is not installed or could not start. Run: uv run playwright install chromium"""


class BrowserRenderer:
    """One headless Chromium shared by every reader. Thread-safe; call from any event loop."""

    def __init__(self, *, user_agent: str, timeout_seconds: float = 30.0, max_bytes: int = 4_000_000, resolver=resolve, concurrency: int = 3) -> None:
        self.user_agent = user_agent
        self.timeout_ms = int(timeout_seconds * 1000)
        self.max_bytes = max_bytes
        self.resolver = resolver
        self.concurrency = concurrency
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._ready = threading.Event()
        self._start_error: BaseException | None = None
        self._browser = None
        self._playwright = None
        self._slots: asyncio.Semaphore | None = None
        self._public: dict[str, bool] = {}
        self._lock = threading.Lock()

    # ---------- lifecycle ----------

    def _thread_main(self) -> None:
        loop = asyncio.ProactorEventLoop() if sys.platform == "win32" else asyncio.new_event_loop()  # type: ignore[attr-defined]
        asyncio.set_event_loop(loop)
        self._loop = loop
        try:
            loop.run_until_complete(self._launch())
        except BaseException as error:  # noqa: BLE001 - reported to the caller
            self._start_error = error
            self._ready.set()
            loop.close()
            return
        self._ready.set()
        loop.run_forever()
        loop.run_until_complete(self._shutdown())
        loop.close()

    async def _launch(self) -> None:
        from playwright.async_api import async_playwright

        self._playwright = await async_playwright().start()
        self._browser = await self._playwright.chromium.launch(headless=True, args=["--disable-dev-shm-usage", "--no-first-run"])
        self._slots = asyncio.Semaphore(self.concurrency)

    async def _shutdown(self) -> None:
        try:
            if self._browser is not None:
                await self._browser.close()
            if self._playwright is not None:
                await self._playwright.stop()
        except Exception:  # noqa: BLE001
            pass

    def start(self) -> None:
        with self._lock:
            if self._thread is None:
                self._thread = threading.Thread(target=self._thread_main, name="browser", daemon=True)
                self._thread.start()
        self._ready.wait(60)
        if self._start_error is not None or self._browser is None:
            raise BrowserUnavailable(f"The browser could not start ({self._start_error}). Run: uv run playwright install chromium")

    def close(self) -> None:
        if self._loop is not None and self._loop.is_running():
            self._loop.call_soon_threadsafe(self._loop.stop)
        if self._thread is not None:
            self._thread.join(10)
        self._thread = None

    # ---------- rendering ----------

    async def render(self, url: str, *, scroll_steps: int = 8, wait_ms: int = 1500, screenshot: bool = False) -> RenderedPage:
        """Open a page and return its finished HTML. Await from any event loop."""
        await asyncio.to_thread(check_public, url, self.resolver)  # before Chrome is even started
        await asyncio.to_thread(self.start)
        assert self._loop is not None
        future: Future = asyncio.run_coroutine_threadsafe(self._render(url, scroll_steps, wait_ms, screenshot), self._loop)
        return await asyncio.wrap_future(future)

    def _is_public(self, url: str) -> bool:
        host = (urlsplit(url).hostname or "").lower()
        if host not in self._public:
            try:
                check_public(url, self.resolver)
                self._public[host] = True
            except UnsafeAddress:
                self._public[host] = False
        return self._public[host]

    async def _render(self, url: str, scroll_steps: int, wait_ms: int, screenshot: bool) -> RenderedPage:
        await asyncio.to_thread(check_public, url, self.resolver)
        assert self._browser is not None and self._slots is not None
        async with self._slots:
            context = await self._browser.new_context(
                user_agent=self.user_agent,
                viewport={"width": 1366, "height": 900},
                java_script_enabled=True,
                service_workers="block",
                accept_downloads=False,
            )
            payloads: list[dict[str, Any]] = []
            count = {"requests": 0}
            site = site_key(url)

            async def guard(route) -> None:
                request = route.request
                count["requests"] += 1
                host = (urlsplit(request.url).hostname or "").lower()
                if (
                    request.resource_type in BLOCKED_TYPES
                    or count["requests"] > MAX_REQUESTS
                    or not request.url.startswith(("http://", "https://"))
                    or any(host == h or host.endswith("." + h) for h in BLOCKED_HOSTS)
                ):
                    await route.abort()
                    return
                if not await asyncio.to_thread(self._is_public, request.url):
                    await route.abort("addressunreachable")
                    return
                try:
                    # Fetch by hand without following redirects: the browser then requests
                    # the next hop itself, and that request comes back through this check.
                    response = await route.fetch(max_redirects=0, timeout=self.timeout_ms)
                    await route.fulfill(response=response)
                except Exception:  # noqa: BLE001 - a failed sub-request must not stop the page
                    try:
                        await route.abort()
                    except Exception:  # noqa: BLE001
                        pass

            async def on_response(response) -> None:
                if len(payloads) >= MAX_JSON_PAYLOADS:
                    return
                kind = response.headers.get("content-type", "")
                if "json" not in kind or response.request.resource_type not in ("xhr", "fetch") or site_key(response.url) != site:
                    return
                try:
                    body = await response.body()
                    if len(body) <= MAX_JSON_BYTES:
                        payloads.append({"url": response.url, "data": json.loads(body)})
                except Exception:  # noqa: BLE001
                    pass

            await context.route("**/*", guard)
            page = await context.new_page()
            page.on("response", lambda r: asyncio.ensure_future(on_response(r)))
            try:
                response = await page.goto(url, wait_until="domcontentloaded", timeout=self.timeout_ms)
                try:
                    await page.wait_for_load_state("networkidle", timeout=min(8000, self.timeout_ms))
                except Exception:  # noqa: BLE001 - some pages never go quiet; read what is there
                    pass
                if scroll_steps:
                    try:
                        await page.evaluate(SCROLL_JS, scroll_steps)
                    except Exception:  # noqa: BLE001
                        pass
                await page.wait_for_timeout(wait_ms)
                html = await page.content()
                shot = await page.screenshot(full_page=True, type="jpeg", quality=60) if screenshot else None
                return RenderedPage(
                    url=page.url,
                    status_code=response.status if response else 0,
                    html=html[: self.max_bytes],
                    fetched_at=datetime.now(UTC),
                    json_payloads=payloads,
                    screenshot=shot,
                )
            finally:
                await context.close()


_shared: BrowserRenderer | None = None
_shared_lock = threading.Lock()


def shared_renderer(user_agent: str, timeout_seconds: float = 30.0) -> BrowserRenderer:
    """One browser for the whole process; it starts on first use."""
    global _shared
    with _shared_lock:
        if _shared is None:
            _shared = BrowserRenderer(user_agent=user_agent, timeout_seconds=timeout_seconds)
        return _shared


def close_shared() -> None:
    global _shared
    with _shared_lock:
        if _shared is not None:
            _shared.close()
            _shared = None
