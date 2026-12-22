"""`python3 -m unittest tests.test_x` imports this first: the run gets its own
home here, and tests/ is on sys.path for the test file's own `import own_home`."""
import sys
from pathlib import Path

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import own_home  # noqa: E402,F401
