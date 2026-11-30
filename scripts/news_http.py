#!/usr/bin/env python3
"""HTTP and HTML utilities used by the canonical news archive."""
from __future__ import annotations

import re
import urllib.request
from html.parser import HTMLParser

def request(url: str, timeout: int, max_bytes: int = 2_000_000) -> tuple[bytes, str, str]:
    req = urllib.request.Request(url, headers={
        "User-Agent": "SportBotNewsResearch/0.1 (+https://github.com/TerentievKirill/SportBot)",
        "Accept": "text/html,application/json;q=0.9,*/*;q=0.5",
    })
    with urllib.request.urlopen(req, timeout=timeout) as response:
        content_type = response.headers.get("Content-Type", "")
        final_url = response.url
        payload = response.read(max_bytes + 1)
    if len(payload) > max_bytes:
        raise ValueError("Response too large")
    return payload, content_type, final_url


class ArticleParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.meta: dict[str, str] = {}
        self.title = ""
        self.headline = ""
        self.paragraphs: list[str] = []
        self._skip = 0
        self._p = False
        self._title = False
        self._h1 = False
        self._buf: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if tag in ("script", "style", "noscript", "svg"):
            self._skip += 1
            return
        if self._skip:
            return
        if tag == "meta":
            key = (attributes.get("property") or attributes.get("name") or "").lower()
            content = attributes.get("content")
            if key and content:
                self.meta[key] = content.strip()
        if tag in ("p", "title", "h1"):
            self._buf = []
            self._p = tag == "p"
            self._title = tag == "title"
            self._h1 = tag == "h1"

    def handle_data(self, data: str) -> None:
        if self._skip == 0 and (self._p or self._title or self._h1):
            self._buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style", "noscript", "svg") and self._skip:
            self._skip -= 1
            return
        if self._skip:
            return
        if tag in ("p", "title", "h1"):
            value = " ".join(" ".join(self._buf).split())
            if value:
                if tag == "p" and len(value) >= 35:
                    self.paragraphs.append(value)
                elif tag == "title":
                    self.title = value
                elif tag == "h1" and not self.headline:
                    self.headline = value
            self._p = self._title = self._h1 = False
            self._buf = []


def normalize_date(value: str | None) -> str | None:
    if not value:
        return None
    match = re.match(r"^(\d{4}-\d{2}-\d{2})", value)
    if match:
        return match.group(1)
    match = re.match(r"^(\d{8})T?\d*", value)
    if match:
        day = match.group(1)
        return day[:4] + "-" + day[4:6] + "-" + day[6:]
    return None


