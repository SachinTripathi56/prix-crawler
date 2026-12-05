"""Address checks for anything a user asks us to fetch.

Users type website addresses that our server then requests, so every address and
every redirect is checked: only http(s), standard ports, and hosts that resolve to
public internet addresses. This stops the reader from being pointed at our own
machine or private network."""

import ipaddress
import re
import socket
from urllib.parse import urljoin, urlsplit, urlunsplit

HOST_PATTERN = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{1,62}$")


class UnsafeAddress(ValueError):
    """The address is malformed or points somewhere we must not fetch."""


def normalise_site(raw: str) -> str:
    """Turn 'Store.com/shop' or 'https://store.com' into 'https://store.com'."""
    value = raw.strip()
    if not value or len(value) > 300 or any(c.isspace() for c in value):
        raise UnsafeAddress("Enter a website like yourstore.com.")
    if "://" not in value:
        value = "https://" + value
    parts = urlsplit(value)
    if parts.scheme not in {"http", "https"}:
        raise UnsafeAddress("Only http and https websites can be read.")
    host = (parts.hostname or "").lower().rstrip(".")
    if not HOST_PATTERN.match(host):
        raise UnsafeAddress("Enter a website like yourstore.com.")
    if parts.port not in (None, 80, 443):
        raise UnsafeAddress("Only websites on standard ports can be read.")
    if parts.username or parts.password:
        raise UnsafeAddress("Website addresses with a login in them are not allowed.")
    return urlunsplit((parts.scheme, host, "", "", ""))


def site_key(url: str) -> str:
    """'https://www.store.com/x' -> 'store.com'. Used to group pages by site."""
    host = (urlsplit(url).hostname or "").lower()
    return host.removeprefix("www.")


def same_site(url: str, site: str) -> bool:
    return site_key(url) == site_key(site)


def clean_link(base: str, href: str) -> str | None:
    """Resolve a link on a page; drop fragments, queries and non-web links."""
    href = href.strip()
    if not href or href.startswith(("#", "mailto:", "tel:", "javascript:", "data:")):
        return None
    parts = urlsplit(urljoin(base, href))
    if parts.scheme not in {"http", "https"}:
        return None
    path = parts.path or "/"
    return urlunsplit((parts.scheme, (parts.hostname or "").lower(), path, "", ""))


def is_public_ip(ip: str) -> bool:
    address = ipaddress.ip_address(ip)
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    return address.is_global and not address.is_multicast


def resolve(host: str) -> list[str]:
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except socket.gaierror as error:
        raise UnsafeAddress(f"{host} could not be found.") from error
    return sorted({info[4][0] for info in infos})


def check_public(url: str, resolver=resolve) -> None:
    """Raise UnsafeAddress unless every address the host resolves to is public."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme not in {"http", "https"} or not HOST_PATTERN.match(host):
        raise UnsafeAddress(f"{url} is not a website address we can read.")
    if parts.port not in (None, 80, 443):
        raise UnsafeAddress(f"{url} uses a port we do not read.")
    addresses = resolver(host)
    if not addresses or not all(is_public_ip(a) for a in addresses):
        raise UnsafeAddress(f"{host} points to a private or reserved address.")
