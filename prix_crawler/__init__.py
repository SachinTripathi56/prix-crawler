"""Prix AI website reader. See README.md."""

from .dataset import collect
from .extract import extract_page, summarise_site
from .tools import make_reader, scrape, site_map
from .browser import close_shared
from .urls import UnsafeAddress, normalise_site

__all__ = ["UnsafeAddress", "close_shared", "collect", "extract_page", "make_reader", "normalise_site", "scrape", "site_map", "summarise_site"]
