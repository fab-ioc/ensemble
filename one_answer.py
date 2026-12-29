"""One answer for the pages that ask the same at once (ED-540).

Several open pages poll a chat with the very same request. When the hub is
busy the next ones come while the first is still being answered, and working
each out anew was over a quarter of all it computed for the pages.

Who asks while the same is under way waits for the *next* answer, which is
made once for all who wait: it begins after each of them asked, so nobody is
given anything older than an answer of its own would be.
"""
from __future__ import annotations

import threading

import hub_metrics


class _Making:
    def __init__(self):
        self.done = threading.Event()
        self.next: _Making | None = None        # the one made for who waited for this
        self.ok, self.out = False, None

    def wait(self) -> None:
        while not self.done.wait(0.25):
            hub_metrics.checkpoint()            # its page is gone: it stops waiting


class OneAnswer:
    def __init__(self):
        self._lock = threading.Lock()
        self._making: dict = {}

    def get(self, key, make):
        """``make()``, or what it gave another that asked ``key`` when nobody
        had begun yet. An error is only its own request's: who waited for it
        makes its own answer."""
        with self._lock:
            before = self._making.get(key)
            if before is None:
                mine = self._making[key] = _Making()
        if before is not None:
            before.wait()
            with self._lock:
                # Begun since ``before`` ended, so after this request came.
                mine = before.next or self._making.get(key)
                if mine is None:
                    mine = before.next = self._making[key] = _Making()
                    before = None
            if before is not None:
                mine.wait()
                return mine.out if mine.ok else make()
        try:
            with hub_metrics.shared():          # its own page gone: the others still wait for it
                mine.out = make()
            mine.ok = True
            return mine.out
        finally:
            with self._lock:
                if self._making.get(key) is mine:
                    del self._making[key]
            mine.done.set()
