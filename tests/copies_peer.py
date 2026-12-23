"""Copies of the hub for the tests of copies.py: each a process of its own that
runs what it is told, on one throwaway state (test_copies.py)."""
from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import time
import traceback
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


class Peer:
    """A process with its own Python. ``peer("expression")`` gives its value,
    ``peer.run("statements")`` runs them; names stay from call to call."""

    def __init__(self, home: Path, setup: str = "", env: dict | None = None, share: bool = True):
        self.home = Path(home)
        full = {**os.environ, "HOME": str(home), "USERPROFILE": str(home), "PYTHONUTF8": "1",
                "ENSEMBLE_SHARED_STATE": "1", **(env or {})}
        self.proc = subprocess.Popen([sys.executable, str(Path(__file__).resolve())], cwd=REPO, env=full,
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8")
        self.setup, self.share = setup, share

    def begin(self) -> "Peer":
        self.run(self.setup)
        if self.share:
            self.run("import copies\nfrom pathlib import Path\n"
                     f"copies.start(Path({str(self.home / '.ensemble')!r}))")
        return self

    def send(self, code: str, how: str) -> None:
        self.proc.stdin.write(json.dumps([how, code]) + "\n")
        self.proc.stdin.flush()

    def answer(self):
        line = self.proc.stdout.readline()
        if not line:
            raise AssertionError(f"the copy ended ({self.proc.wait(5)})")
        ok, value = json.loads(line)
        if not ok:
            raise AssertionError("in the other copy:\n" + value)
        return value

    def run(self, code: str) -> None:
        self.send(code, "exec")
        self.answer()

    def __call__(self, code: str):
        self.send(code, "eval")
        return self.answer()

    def soon(self, code: str, want=True, within: float = 1.0):
        """``code`` gives ``want`` within a second."""
        end = time.monotonic() + within
        while True:
            got = self(code)
            if got == want:
                return got
            if time.monotonic() > end:
                raise AssertionError(f"{code}: {got!r}, not {want!r}, after {within} s")
            time.sleep(0.02)

    def kill(self) -> None:
        self.proc.kill()
        self.proc.wait(10)

    def close(self) -> None:
        with contextlib.suppress(OSError):
            self.proc.stdin.close()
        try:
            self.proc.wait(10)
        except subprocess.TimeoutExpired:
            self.kill()
        self.proc.stdout.close()


@contextlib.contextmanager
def copies_of_hub(home: Path, setup: str = "", n: int = 2, **kw):
    peers = [Peer(home, setup, **kw) for _ in range(n)]     # they load at the same time
    try:
        yield [p.begin() for p in peers]
    finally:
        for p in peers:
            p.close()


def _serve() -> None:
    out, sys.stdout = sys.stdout, sys.stderr        # what the code prints is not an answer
    names: dict = {"__name__": "peer"}
    for line in sys.stdin:
        how, code = json.loads(line)
        try:
            value = eval(code, names) if how == "eval" else exec(code, names)    # noqa: S307
            answer = json.dumps([True, value], default=str)
        except BaseException:       # noqa: BLE001 — told to the test
            answer = json.dumps([False, traceback.format_exc()])
        out.write(answer + "\n")
        out.flush()
    os._exit(0)


if __name__ == "__main__":
    sys.path.insert(0, str(REPO))
    _serve()
