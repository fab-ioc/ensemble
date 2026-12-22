"""The optional environment that reads video captures (#511, experimental).

faster-whisper, PyAV and Pillow, a Python of their own and the speech model:
about 2 GB, in the hub's private folder and nowhere else. Ensemble does without,
and **nothing is downloaded until a person asks**. It is made the same way from
the source and in the packaged apps, which cannot count on a Python on the
machine: one small program, uv, brings the Python.

::

    ~/.ensemble/capture-tools/
        setup.json      asked for, how far it is, or why it failed; gone when it is all here
        uv[.exe]        pinned below by its hash
        python/         the Python uv installed (3.12)
        env/            the environment: requirements-captures.txt, every file by its hash
        env.json        written when env/ is whole
        model/          the speech model, pinned below; model.json when it is whole

The hub's side reads this folder and never keeps it in memory. The making is a
program of its own (``python3 capture_tools.py <state folder>``, in the app
``--run capture_tools``), started by ``capture_jobs.py``. Stopped halfway, it
goes on where it was. Standard library only.
"""
from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import os
import platform
import shutil
import signal
import subprocess
import sys
import tarfile
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

import app_version
import durable
import fslinks
import state_db

FOLDER = "capture-tools"
ENV_VERSION = 1                 # raised when an environment made before is of no use any more
ENV_NEEDS = 1_400_000_000       # disk: the Python and the libraries, downloaded and unpacked
KEEP_FREE = 1_000_000_000       # disk: for everything else, the hub's own files among it
DOWNLOAD = 2_000_000_000        # said before a person asks for it
PYTHON = "3.12"
USER_AGENT = "Ensemble-captures"

UV_URL = "https://github.com/astral-sh/uv/releases/download/0.14.0/"
UV = {("linux", "x86_64"): ("uv-x86_64-unknown-linux-gnu.tar.gz",
                            "5ef099434875a9c9178db4c6d058b829f9b0619aaf9258ee38dec848acc216b9"),
      ("linux", "arm64"): ("uv-aarch64-unknown-linux-gnu.tar.gz",
                           "8c02faed8eca1fba99194a9ee56c4795ff78d894bb28559cc2898257d7a88fef"),
      ("darwin", "arm64"): ("uv-aarch64-apple-darwin.tar.gz",
                            "9f29a3f22aff771cb5695eb5e3f77e359177e6d09ea0278b0aa3928ec6b63fb1"),
      ("win32", "x86_64"): ("uv-x86_64-pc-windows-msvc.zip",
                            "4599e5fcab7f4eb1c1524c2ead0a95f825971b5d32015cdc22477193b4b7e27f"),
      ("win32", "arm64"): ("uv-aarch64-pc-windows-msvc.zip",
                           "8499027486706f43a068b484e8ff22cc2eafe84d9207da46de848832544ff404")}

# faster-whisper's large-v3-turbo (MIT), at one revision.
MODEL_REVISION = "0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf"
MODEL_URL = f"https://huggingface.co/mobiuslabsgmbh/faster-whisper-large-v3-turbo/resolve/{MODEL_REVISION}/"
MODEL = {"config.json": (2263, "b0253ea6c0d3bea6b1e19e91a02acfd3b53f4467362efcb5a3e6b16c9b3a9b7e"),
         "preprocessor_config.json": (340, "7ccc62c6f2765af1f3b46c00c9b5894426835a05021c8b9c01eecb6dfb542711"),
         "tokenizer.json": (2710337, "297b13372ac43916285644fb9687add3cc62ee2a1adb60da3dc25cc94c1871fd"),
         "vocabulary.json": (1068114, "c69260f2ab26d659b7c398f9a2b2b48ed0df16c3b47d7326782fd9cba71690c1"),
         "model.bin": (1617884929, "e76620f83d5f5b69efd3d87e3dc180c1bd21df9fbebacfd4335e5e1efcc018da")}


class Failed(Exception):
    def __init__(self, code: str, reason: str):
        super().__init__(reason)
        self.code, self.reason = code, reason


def folder(state_dir) -> Path:
    return Path(state_dir) / FOLDER


def python(state_dir) -> Path:
    env = folder(state_dir) / "env"
    return env / "Scripts" / "python.exe" if os.name == "nt" else env / "bin" / "python"


def model(state_dir) -> Path:
    return folder(state_dir) / "model"


def _json(path: Path) -> dict:
    try:
        v = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return v if isinstance(v, dict) else {}


def _machine() -> tuple[str, str]:
    m = platform.machine().lower()
    return sys.platform, {"amd64": "x86_64", "aarch64": "arm64"}.get(m, m)


def unsupported() -> str:
    """Why this machine cannot have the tools; "" when it can."""
    if _machine() in UV:
        if sys.platform == "darwin" and int((platform.mac_ver()[0] or "0").split(".")[0]) < 14:
            return "Transcripts need macOS 14 or newer."
        return ""
    if sys.platform == "darwin":
        return "Transcripts need a Mac with Apple silicon: the speech tools are not made for Intel Macs any more."
    return "The speech tools are not made for this kind of machine."


def _env_ready(state_dir) -> bool:
    return _json(folder(state_dir) / "env.json").get("version") == ENV_VERSION and python(state_dir).exists()


def _model_ready(state_dir) -> bool:
    return _json(folder(state_dir) / "model.json").get("revision") == MODEL_REVISION


def ready(state_dir) -> bool:
    return _env_ready(state_dir) and _model_ready(state_dir)


def state(state_dir) -> dict:
    """What a panel shows. ``state``: ready; missing; no_model (only the model
    is missing); installing, with ``step`` and ``at`` (0 to 1); failed, with a
    ``reason``; unsupported, with a ``reason``."""
    if ready(state_dir):
        return {"state": "ready"}
    why = unsupported()
    if why:
        return {"state": "unsupported", "reason": why}
    s = _json(folder(state_dir) / "setup.json")
    if s.get("state") == "asked":
        return {"state": "installing", "step": s.get("step") or "program", "at": s.get("at") or 0}
    size = {"download": sum(n for n, _ in MODEL.values()) if _env_ready(state_dir) else DOWNLOAD}
    if s.get("state") == "failed":
        return {"state": "failed", "code": s.get("code") or "ended",
                "reason": s.get("reason") or "The setup did not finish.", **size}
    return {"state": "no_model" if _env_ready(state_dir) else "missing", **size}


def asked(state_dir) -> bool:
    return _json(folder(state_dir) / "setup.json").get("state") == "asked"


def note(state_dir, **what) -> None:
    durable.write_text(folder(state_dir) / "setup.json", json.dumps(what))


@contextlib.contextmanager
def _held(state_dir):
    """One change of setup.json at a time, also from another process of the hub."""
    end = time.monotonic() + 15
    with open(folder(state_dir) / "setup.lock", "ab+", buffering=0) as f:
        while not state_db._try_lock(f, shared=False):
            if time.monotonic() > end:
                raise OSError("setup.lock is held")
            time.sleep(.02)
        yield


def ask(state_dir) -> None:
    """A person asked for the tools: the downloads may start."""
    folder(state_dir).mkdir(parents=True, exist_ok=True, mode=0o700)
    with _held(state_dir):
        if not asked(state_dir):
            note(state_dir, state="asked", step="program", at=0)


def note_asked(state_dir, **what) -> bool:
    """``note``, unless it was called off meanwhile: False then, and nothing is
    written, so a cancel is never undone."""
    with _held(state_dir):
        if not asked(state_dir):
            return False
        note(state_dir, **what)
        return True


def _why_broken(state_dir) -> str:
    """"" when every library of the environment can be loaded, or when that cannot be told just now."""
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        r = subprocess.run([str(python(state_dir)), "-I", "-c", "import av, faster_whisper, numpy, PIL.Image"],
                           env=outside_env("PYTHON", "HF_", "CT2_"), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.PIPE, creationflags=flags, timeout=300)
    except subprocess.TimeoutExpired:
        return ""
    except OSError as e:
        gone = isinstance(e, (FileNotFoundError, PermissionError, NotADirectoryError)) or e.errno == errno.ENOEXEC
        return repr(e) if gone else ""
    if r.returncode in (0, -1, -2, -9, -15):            # ended from outside, out of memory perhaps: not told
        return ""
    return r.stderr.decode("utf-8", "replace").strip()[-2000:] or f"ended with {r.returncode}"


def broken(state_dir) -> bool:
    """A reading ended without a word: are the tools damaged? Then they are not
    ready any more, and a person's setup makes the environment anew."""
    why = _why_broken(state_dir)
    if not why:
        return False
    print(f"[captures] the speech tools are damaged: {why}", flush=True)
    with _held(state_dir):
        (folder(state_dir) / "env.json").unlink(missing_ok=True)
        if not asked(state_dir):
            note(state_dir, state="failed", code="broken",
                 reason="The speech tools are damaged. Set them up again; the recordings wait for it.")
    return True


def forget(state_dir) -> None:
    """Not asked for any more. What is downloaded already stays, to go on from."""
    if folder(state_dir).is_dir():
        with _held(state_dir), contextlib.suppress(FileNotFoundError):
            os.unlink(folder(state_dir) / "setup.json")


# ---------------------------------------------------------------------------
# Making it: a program of its own
# ---------------------------------------------------------------------------

def tell(**what) -> None:
    sys.stdout.write(json.dumps(what) + "\n")
    sys.stdout.flush()


def fetch(url: str, to: Path, sha: str, size: int = 0, step: str = "") -> None:
    """``url`` as ``to``, whole and with this hash, or not there at all. One cut
    short is gone on with."""
    part = to.with_name(to.name + ".part")
    for again in (False, True):
        have = part.stat().st_size if part.exists() else 0
        h = hashlib.sha256()
        if have:
            with open(part, "rb") as f:
                while chunk := f.read(1 << 20):
                    h.update(chunk)
        if not (size and have == size):
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            if have:
                req.add_header("Range", f"bytes={have}-")
            try:
                r = urllib.request.urlopen(req, timeout=60)
            except urllib.error.HTTPError as e:
                if e.code == 416 and not again:         # more here than there is: not that file
                    part.unlink()
                    continue
                raise
            with r, open(part, "ab" if have and r.status == 206 else "wb") as f:
                if have and r.status != 206:
                    have, h = 0, hashlib.sha256()
                told = 0.0
                while chunk := r.read(1 << 20):
                    f.write(chunk)
                    h.update(chunk)
                    have += len(chunk)
                    if step and size and time.monotonic() - told > 1:
                        told = time.monotonic()
                        tell(step=step, at=round(have / size, 3))
                f.flush()
                os.fsync(f.fileno())
        if h.hexdigest() == sha:
            os.replace(part, to)
            return
        if size and have < size:
            raise Failed("no_network", "The download stopped halfway. Try again: it goes on where it was.")
        part.unlink()                   # damaged, or another file: once more from the start
    raise Failed("bad_download", f"{to.name} did not arrive as it was published, so it was not used. Try again later.")


def _uv(d: Path) -> Path:
    name, sha = UV[_machine()]
    exe = d / ("uv.exe" if os.name == "nt" else "uv")
    pack = d / name
    fetch(UV_URL + name, pack, sha)
    want = exe.name
    if name.endswith(".zip"):
        with zipfile.ZipFile(pack) as z:
            data = z.read(next(n for n in z.namelist() if n.split("/")[-1] == want))
    else:
        with tarfile.open(pack) as t:
            data = t.extractfile(next(m for m in t if m.isfile() and m.name.split("/")[-1] == want)).read()
    exe.unlink(missing_ok=True)
    exe.write_bytes(data)
    exe.chmod(0o755)
    pack.unlink()
    return exe


def outside_env(*without: str) -> dict:
    """The environment for a program that is not Ensemble's, without the
    variables that begin so. The packaged Linux app points LD_LIBRARY_PATH at its own
    libraries and keeps the person's beside it; the app started by the app may keep
    the first one's there, so its own folder never goes along."""
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(without)}
    theirs = env.pop("LD_LIBRARY_PATH_ORIG", None)
    if theirs is None and app_version.packaged():
        env.pop("LD_LIBRARY_PATH", None)
    elif theirs is not None:
        own = getattr(sys, "_MEIPASS", None)
        env["LD_LIBRARY_PATH"] = os.pathsep.join(
            p for p in theirs.split(os.pathsep) if p and not (own and Path(p).is_relative_to(own)))
        if not env["LD_LIBRARY_PATH"]:
            del env["LD_LIBRARY_PATH"]
    return env


def still_needs(state_dir) -> int:
    """The free disk space to go on with: for what is not here yet."""
    n = KEEP_FREE + (0 if _env_ready(state_dir) else ENV_NEEDS)
    if not _model_ready(state_dir):
        for name, (size, _) in MODEL.items():
            have = 0
            for p in (model(state_dir) / name, model(state_dir) / (name + ".part")):
                with contextlib.suppress(OSError):
                    have = max(have, p.stat().st_size)
            n += max(0, size - have)
    return n


def _run(uv: Path, d: Path, *args: str) -> None:
    # Nothing of the person's own uv or Python setup, and all of it in this folder.
    env = outside_env("UV_", "PYTHON", "VIRTUAL_ENV", "CONDA")
    env.update(UV_CACHE_DIR=str(d / "uv-cache"), UV_PYTHON_INSTALL_DIR=str(d / "python"), UV_NO_CONFIG="1",
               UV_NO_PROGRESS="1")
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    r = subprocess.run([str(uv), *args], cwd=str(d), env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                       stderr=subprocess.STDOUT, creationflags=flags)
    if r.returncode:
        out = r.stdout.decode("utf-8", "replace").strip()
        print(out, file=sys.stderr, flush=True)
        if any(w in out.lower() for w in ("error sending request", "dns", "timed out", "connect")):
            raise Failed("no_network", "The speech tools could not be downloaded: no connection. Try again.")
        raise Failed("not_installed", "The speech tools could not be installed. Details are in logs/captures.log.")


def make(state_dir) -> None:
    d = folder(state_dir)
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    need, free = still_needs(state_dir), shutil.disk_usage(d).free
    if free < need:
        raise Failed("disk_full", f"The speech tools need {need / 1e9:.1f} GB of free disk space to be set up; "
                                  f"{free / 1e9:.1f} GB is free.")
    if not _env_ready(state_dir):
        tell(step="program", at=0)
        uv = _uv(d)
        tell(step="libraries", at=0)
        (d / "env.json").unlink(missing_ok=True)
        if (d / "env").exists():        # not whole, or damaged: then its Python may be too
            for old in (d / "env", d / "python"):
                if old.exists():
                    fslinks.remove_tree(old)
        _run(uv, d, "venv", "--managed-python", "--python", PYTHON, str(d / "env"))
        tell(step="libraries", at=.2)
        _run(uv, d, "pip", "install", "--python", str(python(state_dir)), "--require-hashes", "--only-binary", ":all:",
             "-r", str(Path(__file__).resolve().parent / "requirements-captures.txt"))
        why = _why_broken(state_dir)
        if why:
            print(why, file=sys.stderr, flush=True)
            raise Failed("not_installed", "The speech tools were installed but do not start on this machine. "
                                          "Details are in logs/captures.log.")
        with contextlib.suppress(OSError):
            fslinks.remove_tree(d / "uv-cache")
        durable.write_text(d / "env.json", json.dumps({"version": ENV_VERSION}))
    if not _model_ready(state_dir):
        m = model(state_dir)
        m.mkdir(exist_ok=True)
        for name, (size, sha) in MODEL.items():
            if not (m / name).is_file():
                fetch(MODEL_URL + name, m / name, sha, size, "model" if name == "model.bin" else "")
        durable.write_text(d / "model.json", json.dumps({"revision": MODEL_REVISION}))
    tell(done=True)


def _watch_hub() -> None:
    """The hub is gone: this goes too, and what it started."""
    with contextlib.suppress(OSError):
        while os.read(0, 4096):
            pass
    if os.name != "nt" and os.getpgrp() == os.getpid():
        os.killpg(os.getpid(), signal.SIGKILL)
    os._exit(0)


def main(argv: list[str]) -> int:
    if hasattr(os, "nice"):
        os.nice(15)
        with contextlib.suppress(OSError):
            # A group of its own, to be ended as one; not a session of its own,
            # where Linux would no longer hold its low priority against the hub's.
            os.setpgrp()
    if os.name == "nt":                 # no groups there: a job takes the installer along, however this ends
        import workspace_search
        with contextlib.suppress(OSError):
            workspace_search._children_die_with_me()
    threading.Thread(target=_watch_hub, daemon=True).start()
    try:
        make(Path(argv[0]))
        return 0
    except Failed as e:
        tell(failed=e.code, reason=e.reason)
    except urllib.error.HTTPError as e:
        print(repr(e), file=sys.stderr, flush=True)
        tell(failed="refused", reason=f"The server with the speech tools refused the download (error {e.code}). "
                                      "Try again later.")
    except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
        print(repr(e), file=sys.stderr, flush=True)
        tell(failed="no_network", reason="The speech tools could not be downloaded: no connection. Try again: it goes "
                                         "on where it was.")
    except OSError as e:
        print(repr(e), file=sys.stderr, flush=True)
        tell(failed="not_saved", reason=f"The speech tools could not be saved ({e.strerror or e}).")
    return 1


if __name__ == "__main__":
    code = main(sys.argv[1:])
    sys.stdout.flush()
    os._exit(code)          # the thread above still reads
