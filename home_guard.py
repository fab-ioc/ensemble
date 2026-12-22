"""The hub's code is not for a test that still has the person's own home (ED-508).

The modules that work out the person's ~/.ensemble when they are imported
(backends/base.py, usage.py) import this one. When a file of
this repository's tests/ (test_*.py) is what is importing them, and the run has
no home of its own (tests/own_home.py), the import is refused: such a run once
made projects and rooms in a live hub. Anywhere else it does nothing: an
installed hub has no tests/ and nothing that sets the mark.
"""
import os
import sys


def _test_importing_us() -> str:
    """The tests/test_*.py on this import's stack, or ""."""
    tests = os.path.normcase(os.path.join(os.path.dirname(os.path.realpath(__file__)), "tests"))
    frame = sys._getframe(1)
    while frame is not None:
        name = frame.f_code.co_filename
        if os.path.basename(name).startswith("test_"):
            path = os.path.realpath(name)     # a symlinked checkout is this one too
            if os.path.normcase(os.path.dirname(path)) == tests:
                return path
        frame = frame.f_back
    return ""


if "own_home" not in sys.modules and not os.environ.get("ENSEMBLE_TEST_HOME"):
    _test = _test_importing_us()
    if _test:
        raise ImportError(f"{_test} would use the person's own hub: its first import must be "
                          f"`import own_home` (python3 tests/own_home.py adds it)")
