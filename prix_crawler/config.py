"""Reader settings. Read from environment variables (CRAWLER_USER_AGENT and so on) or a .env
file; an application that has its own settings passes them in with use()."""

from collections.abc import Callable

from pydantic_settings import BaseSettings, SettingsConfigDict


class CrawlerSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    crawler_user_agent: str = "PrixAIBot/0.1 (competitor research; contact via prix-ai site)"
    crawler_pages_per_site: int = 8
    crawler_delay_seconds: float = 1.0
    crawler_timeout_seconds: float = 15.0
    crawler_max_bytes: int = 2_000_000
    # Open pages in headless Chrome when their HTML is a JavaScript shell or the site
    # refuses plain downloads: auto, always, or never. Needs: playwright install chromium
    crawler_render: str = "auto"
    browser_timeout_seconds: float = 30.0


_provider: Callable[[], CrawlerSettings] = CrawlerSettings


def use(provider: Callable[[], CrawlerSettings]) -> None:
    global _provider
    _provider = provider


def get_config() -> CrawlerSettings:
    return _provider()
