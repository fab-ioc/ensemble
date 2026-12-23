"""The page made from a video capture (#513): what the hub puts in, and its check before the video goes.

An agent writes the page's words. The transcript and the pictures it only names,
and the hub puts them in, so no hour of speech is typed again and no picture is
left outside the page:

    {{transcript}}                       the whole transcript, with its times
    {{picture:0001-00-01-23.jpg}}        a picture, as the ``src`` of an ``<img>``

Text in, text out: nothing here touches a capture or decides about a video
(captures.page_made does).
"""
from __future__ import annotations

import html
import re
import unicodedata
from html.parser import HTMLParser

_MARK = re.compile(r"\{\{\s*(?:(transcript)|picture:\s*([^{}\s]+))\s*\}\}")
_UNSEEN = ("script", "style", "template", "title", "noscript", "iframe", "textarea")
# The page is a plain document: these run, or show, something that is not in its own text.
_NOT_PLAIN = {"script", "iframe", "frame", "object", "embed", "portal", "base"}
_LOADS = {"src", "poster", "background"}                    # an attribute the browser fetches, on any element
_SETS = {"srcset", "imagesrcset"}                           # several addresses, each with its size
_WORDS = {"alt", "title", "content", "placeholder", "label", "summary", "value"}      # never read as a style
_INSIDE = r"data:(?:image/|font/|application/(?:x-)?font)"
_CSS_LOAD = re.compile(r"url\(\s*['\"]?\s*(?!" + _INSIDE + r"|#|[\s'\")])|@import|image-set\(|\bsrc\(", re.I)
_CSS_ESCAPE = re.compile(r"\\(?:([0-9a-f]{1,6})\s?|(.))", re.I | re.S)
_NOT_SHOWN = re.compile(r"(?:^|;)\s*display\s*:\s*none\b")


class Wrong(Exception):
    """Why a page is not taken: a plain sentence."""


def clock(seconds: float) -> str:
    s = int(seconds)
    return (f"{s // 3600}:{s // 60 % 60:02d}" if s >= 3600 else str(s // 60)) + f":{s % 60:02d}"


def _clocks(seconds: float) -> tuple[str, str]:
    s = int(seconds)
    return clock(s), f"{s // 3600:02d}:{s // 60 % 60:02d}:{s % 60:02d}"


def fill(page: str, lines: list[dict], picture) -> str:
    """The page with its marks replaced. ``picture(name)`` gives a ``data:``
    address, or None. A mark somebody *said* stays words, also when the page is
    filled again: in one pass, and its braces are written as ``&#123;``."""
    def put(m):
        if m[1]:
            return '<div class="transcript">' + "\n".join(
                f'<p><time>{clock(x["start"])}</time> <b>{"Me" if x["who"] == "me" else "Others"}</b> '
                f'{html.escape(x["text"]).replace("{", "&#123;")}</p>' for x in lines) + "</div>"
        got = picture(m[2])
        if not got:
            raise Wrong(f"The page names a picture the capture does not have: {m[2][:80]}.")
        return got
    return _MARK.sub(put, page)


def _css_loads(css: str) -> bool:
    """A style that fetches something, also with its letters written as ``\\72``."""
    def letter(m):
        n = int(m[1], 16) if m[1] else 0
        return m[2] or (chr(n) if 0 < n < 0x110000 else "?")
    return any(_CSS_LOAD.search(s) for t in (css, html.unescape(css)) for s in (t, _CSS_ESCAPE.sub(letter, t)))


def _addresses(srcset: str) -> list[str]:
    """The addresses of a ``srcset``, split as a browser does: at spaces, for a ``data:`` address holds commas."""
    out, rest = [], srcset
    while rest := rest.lstrip(" \t\r\n\f,"):
        a = rest.split(None, 1)[0]
        rest = rest[len(a):]
        if not a.endswith(","):
            rest = rest.partition(",")[2]       # its size
        out.append(a.rstrip(","))
    return out


class _Seen(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.words, self.outside, self.pictures, self.tags = [], "", 0, set()
        self.not_plain = ""
        self.styles: list[str] = []
        self._in: list[str] = []

    def handle_starttag(self, tag, attrs):
        self.tags.add(tag)
        if tag in _UNSEEN:
            self._in.append(tag)
        if tag in _NOT_PLAIN:
            self.not_plain = self.not_plain or f"a <{tag}>"
        for k, v in attrs:
            v = (v or "").strip()
            low = v.lower()
            if k == "hidden" or k == "style" and _NOT_SHOWN.search(low):
                self.not_plain = self.not_plain or "a hidden part (hidden, or display:none in its style)"
            elif k.startswith("on"):
                self.not_plain = self.not_plain or f"a script ({k})"
            elif tag == "meta" and k == "http-equiv" and low == "refresh":
                self.not_plain = self.not_plain or "a jump to another page (meta refresh)"
            elif tag in ("set", "animate") and k == "attributename" and low.endswith("href"):
                self.not_plain = self.not_plain or "an address that changes by itself"
            # A link a person clicks loads nothing; any other element's address is fetched.
            fetched = (_addresses(v) if k in _SETS else [v] if k in _LOADS
                       or k in ("href", "xlink:href") and tag not in ("a", "area") and not v.startswith("#") else [])
            bad = [a for a in fetched if a and not a.lower().startswith("data:image/")]
            if bad or k not in _WORDS and not k.startswith(("aria-", "data-")) and not fetched and _css_loads(v):
                self.outside = self.outside or (bad or [v])[0]
            elif tag in ("img", "image") and low.startswith("data:image/"):
                self.pictures += 1

    def handle_startendtag(self, tag, attrs):
        # In HTML a slash closes nothing: <script/> swallows what follows, as it does in a browser.
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if tag in self._in:
            del self._in[self._in.index(tag):]

    def handle_data(self, data):
        if not self._in:
            self.words.append(data)
        elif self._in[-1] == "style":
            self.styles.append(data)


def has_words(lines: list[dict]) -> bool:
    return any(_plain(x["text"]) for x in lines)


def _plain(s: str) -> str:
    """Without its spaces: how a page breaks its lines changes no word."""
    return "".join(unicodedata.normalize("NFC", s).split())


def check(page: str, lines: list[dict]) -> int:
    """Refuse (``Wrong``) a page that does not hold the whole transcript, in
    order and with its times, or is not a plain document with everything in
    it; how many pictures it holds. It finds what an agent does without
    thinking (a picture left outside, a script), not every way to deceive it.
    ``lines`` has words (captures.page_made sees to that)."""
    seen = _Seen()
    seen.feed(page)
    seen.close()
    if not seen.tags & {"html", "body"}:
        raise Wrong("The file is not a web page: it has no <html> or <body>.")
    if seen.not_plain:
        raise Wrong(f"The page has {seen.not_plain}. It must be a plain page, with no hidden part and nothing that runs "
                    "or shows another page.")
    if not seen.outside and _css_loads("".join(seen.styles)):
        seen.outside = "a style"
    if seen.outside:
        raise Wrong(f"The page needs something outside itself ({seen.outside[:80]}). Its pictures and styles must be in it.")
    text, at = _plain("".join(seen.words)), 0
    for x in lines:
        said = _plain(x["text"])
        if not said:
            continue
        i = text.find(said, at)
        # A short word can stand earlier by chance: its time stands right before it.
        while i >= 0 and not any(c in text[at:i] for c in _clocks(x["start"])):
            i = text.find(said, i + 1)
        if i < 0:
            raise Wrong(f"The page does not hold the whole transcript with its times: the line at {clock(x['start'])} "
                        "is missing, changed or out of order.")
        at = i + len(said)
    return seen.pictures
