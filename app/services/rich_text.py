"""Safe rich text for the /docs editor: HTML in, a small allowed set of HTML out, or Markdown.

The output is rebuilt from scratch: only tags and attributes named here can appear in it, and all
text is escaped. Unknown tags disappear but keep their text; scripts and styles go completely.
"""

import re
from html import escape
from html.parser import HTMLParser

_TAGS = {
    "p": "p", "div": "p", "h1": "h3", "h2": "h3", "h3": "h3", "h4": "h4", "h5": "h4", "h6": "h4",
    "ul": "ul", "ol": "ol", "li": "li", "strong": "strong", "b": "strong", "em": "em", "i": "em",
    "a": "a", "blockquote": "blockquote", "code": "code", "pre": "pre", "table": "table",
    "thead": "thead", "tbody": "tbody", "tr": "tr", "th": "th", "td": "td",
}  # fmt: skip
_VOID = {"br", "hr"}
_DROP = {"script", "style", "template", "iframe", "object", "svg", "math", "noscript", "title"}
_LINK = re.compile(r"^(https?://|mailto:|#|/(?!/))", re.IGNORECASE)


class _Cleaner(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.open: list[str] = []
        self.dropping: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _DROP:
            self.dropping.append(tag)
        if self.dropping:
            return
        if tag in _VOID:
            self.out.append(f"<{tag}>")
            return
        name = _TAGS.get(tag)
        if name is None:
            return
        if name == "p" and "p" in self.open:  # browsers nest <div>s: a new line, not a nested <p>
            self._close("p")
        extra = ""
        if name == "a":
            href = re.sub(r"[\x00-\x20]+", "", dict(attrs).get("href") or "")
            if not _LINK.match(href):
                return
            extra = f' href="{escape(href)}"'
            if href.lower().startswith("http"):
                extra += ' target="_blank" rel="noopener noreferrer"'
        self.open.append(name)
        self.out.append(f"<{name}{extra}>")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if not self.dropping and tag in _VOID:
            self.out.append(f"<{tag}>")

    def handle_endtag(self, tag: str) -> None:
        if self.dropping:
            if tag == self.dropping[-1]:
                self.dropping.pop()
            return
        name = _TAGS.get(tag)
        if name in self.open:
            self._close(name)

    def _close(self, name: str) -> None:
        while self.open:
            last = self.open.pop()
            self.out.append(f"</{last}>")
            if last == name:
                return

    def handle_data(self, data: str) -> None:
        if not self.dropping:
            self.out.append(escape(data, quote=False))

    def result(self) -> str:
        self.close()
        while self.open:
            self.out.append(f"</{self.open.pop()}>")
        return re.sub(r"<p>\s*</p>", "", "".join(self.out)).strip()


def clean(html: str) -> str:
    parser = _Cleaner()
    parser.feed(html)
    return parser.result()


class _Markdown(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.lists: list[list] = []
        self.href: list[str] = []
        self.cells: list[str] | None = None
        self.first_row = False
        self.pre = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("p", "blockquote"):
            self.out.append("\n\n" + ("> " if tag == "blockquote" else ""))
        elif tag in ("h3", "h4"):
            self.out.append("\n\n" + ("### " if tag == "h3" else "#### "))
        elif tag in ("ul", "ol"):
            self.lists.append([tag, 0])
            self.out.append("\n")
        elif tag == "li":
            kind = self.lists[-1] if self.lists else ["ul", 0]
            kind[1] += 1
            mark = "- " if kind[0] == "ul" else f"{kind[1]}. "
            self.out.append("\n" + "  " * (len(self.lists) - 1) + mark)
        elif tag in ("strong", "em"):
            self.out.append("**" if tag == "strong" else "*")
        elif tag == "code" and not self.pre:
            self.out.append("`")
        elif tag == "pre":
            self.pre = True
            self.out.append("\n\n```\n")
        elif tag == "a":
            self.href.append(dict(attrs).get("href") or "")
            self.out.append("[")
        elif tag == "br":
            self.out.append("  \n")
        elif tag == "hr":
            self.out.append("\n\n---\n")
        elif tag == "table":
            self.first_row = True
            self.out.append("\n")
        elif tag == "tr":
            self.cells = []
        elif tag in ("th", "td"):
            self.out.append("\x00")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("strong", "em"):
            self.out.append("**" if tag == "strong" else "*")
        elif tag == "code" and not self.pre:
            self.out.append("`")
        elif tag == "pre":
            self.pre = False
            self.out.append("\n```\n")
        elif tag == "a":
            self.out.append(f"]({self.href.pop() if self.href else ''})")
        elif tag in ("ul", "ol") and self.lists:
            self.lists.pop()
        elif tag in ("th", "td") and self.cells is not None:
            start = len(self.out) - 1 - self.out[::-1].index("\x00")
            text = "".join(self.out[start + 1 :])
            del self.out[start:]
            self.cells.append(" ".join(text.split()).replace("|", "\\|"))
        elif tag == "tr" and self.cells is not None:
            self.out.append("\n| " + " | ".join(self.cells) + " |")
            if self.first_row:
                self.out.append("\n|" + " --- |" * len(self.cells))
                self.first_row = False
            self.cells = None

    def handle_data(self, data: str) -> None:
        if self.cells is not None and "\x00" not in self.out and not data.strip():
            return
        self.out.append(data)


def to_markdown(html: str) -> str:
    parser = _Markdown()
    parser.feed(html)
    parser.close()
    return re.sub(r"\n{3,}", "\n\n", "".join(parser.out)).strip()
