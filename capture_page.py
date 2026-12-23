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
_LOADS = {"src", "srcset", "poster", "background"}          # an attribute the browser fetches, on any element
_CSS_LOAD = re.compile(r"url\(\s*['\"]?\s*(?!data:|#|[\s'\")])|@import", re.I)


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


class _Seen(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.words, self.outside, self.pictures, self.tags = [], "", 0, set()
        self._in: list[str] = []

    def handle_starttag(self, tag, attrs):
        self.tags.add(tag)
        if tag in _UNSEEN:
            self._in.append(tag)
        for k, v in attrs:
            v = (v or "").strip()
            low = v.lower()
            fetched = (k in _LOADS or (tag == "link" and k == "href") or (tag == "object" and k == "data")
                       or (tag in ("image", "use", "feimage") and k in ("href", "xlink:href") and not v.startswith("#")))
            if fetched and v and not low.startswith("data:") or k == "style" and _CSS_LOAD.search(v):
                self.outside = self.outside or v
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
        elif self._in[-1] == "style" and _CSS_LOAD.search(data):
            self.outside = self.outside or "a style"


def _plain(s: str) -> str:
    """Without its spaces: how a page breaks its lines changes no word."""
    return "".join(unicodedata.normalize("NFC", s).split())


def check(page: str, lines: list[dict]) -> int:
    """Refuse (``Wrong``) a page that does not show the whole transcript, in
    order and with its times, or needs a file outside itself; how many
    pictures it holds."""
    seen = _Seen()
    seen.feed(page)
    seen.close()
    if not seen.tags & {"html", "body"}:
        raise Wrong("The file is not a web page: it has no <html> or <body>.")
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
