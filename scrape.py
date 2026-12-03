"""Fetch readable page text with the Python standard library."""

from __future__ import annotations

import time
from html.parser import HTMLParser
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen


class _TextExtractor(HTMLParser):
    ignored = {"script", "style", "nav", "footer", "header", "noscript", "svg"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.skip_depth = 0
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag in self.ignored:
            self.skip_depth += 1
        elif not self.skip_depth and tag in {"p", "div", "li", "br", "h1", "h2", "h3", "section"}:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self.ignored and self.skip_depth:
            self.skip_depth -= 1
        elif not self.skip_depth and tag in {"p", "div", "li", "br", "h1", "h2", "h3", "section"}:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self.skip_depth:
            self.parts.append(data)


def scrape_page(url: str) -> str:
    url = url.strip()
    if not url.startswith(("http://", "https://")):
        url = f"https://{url}"
    if not urlparse(url).netloc:
        raise ValueError(f"Invalid website URL: {url!r}")
    request = Request(url, headers={"User-Agent": "RareDiseaseFactSheets/1.0", "Accept": "text/html,application/xhtml+xml"})
    last_error = None
    for attempt in range(3):
        try:
            with urlopen(request, timeout=25) as response:
                raw = response.read(2_000_000)
                charset = response.headers.get_content_charset() or "utf-8"
            parser = _TextExtractor()
            parser.feed(raw.decode(charset, errors="replace"))
            lines = [line.strip() for line in "".join(parser.parts).splitlines()]
            return "\n".join(line for line in lines if line)[:12000]
        except HTTPError as error:
            last_error = error
            if error.code not in {429, 500, 502, 503, 504}:
                break
        except (URLError, TimeoutError, OSError) as error:
            last_error = error
        if attempt < 2:
            time.sleep(attempt + 1)
    raise RuntimeError(f"Could not retrieve source page: {type(last_error).__name__ if last_error else 'unknown network error'}") from last_error
