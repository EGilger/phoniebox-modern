"""Podcast feeds: fetch an RSS feed and return the newest episodes as URLs.

Only the enclosure URLs are needed - MPD streams them directly, so a card can
start within a second or two of the swipe. The feed is cached for
``CACHE_SECONDS`` so that swiping the same card twice does not hammer the
server, but a new episode appears without a restart.
"""

from __future__ import annotations

import logging
import re
import time
import urllib.request
import xml.etree.ElementTree as ET
from typing import Optional

logger = logging.getLogger(__name__)

CACHE_SECONDS = 900
TIMEOUT = 10
USER_AGENT = "Phoniebox-Modern/0.1 (+https://github.com/)"
_cache: dict[str, tuple[float, list[str]]] = {}

ENCLOSURE_RE = re.compile(r'<enclosure[^>]+url="([^"]+)"', re.IGNORECASE)


def feed_tracks(url: str, limit: int = 200) -> list[str]:
    """Return the enclosure URLs of a podcast feed, newest first."""
    now = time.monotonic()
    cached = _cache.get(url)
    if cached and now - cached[0] < CACHE_SECONDS:
        return list(cached[1])

    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            body = response.read().decode("utf-8", errors="replace")
    except Exception as exc:  # noqa: BLE001 - network problems must not crash playback
        logger.error("podcast feed %s: %s", url, exc)
        if cached:
            return list(cached[1])
        raise RuntimeError(f"podcast feed {url} is not reachable: {exc}") from exc

    tracks: list[str] = []
    try:
        root = ET.fromstring(body)
        for enclosure in root.iter("enclosure"):
            href = enclosure.get("url")
            if href:
                tracks.append(href)
    except ET.ParseError:
        # Not well-formed XML: fall back to a regex, many feeds are sloppy.
        tracks = ENCLOSURE_RE.findall(body)

    if not tracks:
        logger.warning("podcast feed %s contains no episodes", url)
    tracks = tracks[:limit]
    _cache[url] = (now, tracks)
    return tracks


def clear_cache(url: Optional[str] = None) -> None:
    if url is None:
        _cache.clear()
    else:
        _cache.pop(url, None)
