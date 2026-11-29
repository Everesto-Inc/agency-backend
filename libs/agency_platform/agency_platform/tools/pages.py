"""HTML → readable text and title, with the standard library only (shared by every service)."""
from html.parser import HTMLParser

_SKIP = {"script", "style", "noscript", "svg", "iframe", "template", "head"}
_BLOCK = {"p", "div", "li", "tr", "br", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "td", "th", "dd", "dt"}


class _Text(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.title: list[str] = []
        self._skip = 0
        self._in_title = False

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag == "title":
            self._in_title = True
        elif tag in _SKIP:
            self._skip += 1
        elif tag in _BLOCK:
            self.parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False
        elif tag in _SKIP and self._skip:
            self._skip -= 1

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title.append(data)
        elif not self._skip:
            self.parts.append(data)


def _parse(html: str) -> _Text:
    p = _Text()
    try:
        p.feed(html)
        p.close()
    except Exception:  # noqa: S110 - broken HTML: keep whatever was read
        pass
    return p


def visible_text(html: str, max_chars: int = 12_000) -> str:
    """Pure: the text a reader sees (no scripts/styles), whitespace squashed, cut at max_chars."""
    return " ".join("".join(_parse(html).parts).split())[:max_chars]


def page_title(html: str) -> str | None:
    t = " ".join("".join(_parse(html).title).split())
    return t[:300] or None
