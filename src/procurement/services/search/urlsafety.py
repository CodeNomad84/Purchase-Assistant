"""Defensive URL checks for externally supplied links.

We never fetch result pages. These checks keep internal/private targets and credential-bearing
URLs out of stored results (and out of any future fetching code).
"""

import ipaddress
from typing import Final
from urllib.parse import urlsplit

MAX_URL_LENGTH: Final = 2048
_BLOCKED_SUFFIXES: Final = (".localhost", ".local", ".internal", ".lan", ".home.arpa", ".corp")


def is_public_http_url(url: str) -> bool:
    if not url or len(url) > MAX_URL_LENGTH or any(c.isspace() or ord(c) < 32 for c in url):
        return False
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower().rstrip(".")
        parts.port  # noqa: B018  (raises ValueError for an invalid port)
    except ValueError:
        return False
    if parts.scheme not in ("http", "https") or not host or parts.username or parts.password:
        return False
    if (
        host == "localhost"
        or host.endswith(_BLOCKED_SUFFIXES)
        or ("." not in host and ":" not in host)
    ):
        return False
    if host.isdigit() or host.startswith("0x"):  # integer / hex encoded IPv4
        return False
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        return True  # a regular DNS name


def host_of(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    return host.removeprefix("www.")
