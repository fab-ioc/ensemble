"""Update now in the built app: from GitHub Releases, not git.

The hub (``dashboard.trigger_update`` when ``app_version.packaged()``):
  1. reads the releases of ``app_version.REPO`` and picks the newest one with an
     update asset for this platform (``pick_release``),
  2. downloads it and ``SHA256SUMS.txt`` and refuses it unless the checksum
     matches (``verify_sha256``),
  3. unpacks it into ``~/.ensemble/update/<version>/``,
  4. copies the running app to ``~/.ensemble/update/helper/`` and starts that
     copy as the helper (``Ensemble --run app_update apply <plan>``), outside
     the hub's process tree. A copy, because Windows will not let a running
     program be moved or overwritten; and the old version's code, which is
     known to start.

The helper (``apply``):
  1. preflight: the new version must start and serve its version on a spare
     port, or the hub is not touched;
  2. asks the hub to note who is running (``/api/restart/snapshot``) and stops it;
  3. swaps the app's entries (``Ensemble.exe`` or ``Ensemble`` on Linux, and
     ``_internal``; or the ``Ensemble.app`` bundle) for the new ones, keeping
     the old ones in ``<install>/.previous`` (``swap_in``);
  4. starts the hub the way it ran (through its LaunchAgent or systemd user
     unit when one ran it), on the same port, and waits for it to serve the
     new version;
  5. rolls back (``swap_back``, start the old one) when it does not
     (``decide``); either way it brings the rooms back (``/api/restart/restore``)
     and writes ``~/.ensemble/update/last.json``.

Standard library only.
"""
from __future__ import annotations

import hashlib
import json
import os
import platform as _platform
import shutil
import socket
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
import update_notes

SUMS_NAME = "SHA256SUMS.txt"
RELEASES_URL = "https://api.github.com/repos/{repo}/releases?per_page=100"
# What's new counts every release newer than the running one (#339): further
# pages are read while a full page is still all newer, up to this many.
RELEASES_MAX_PAGES = 10
USER_AGENT = "Ensemble-updater"
PREVIOUS_DIR = ".previous"
FAILED_DIR = ".failed"
INCOMING_DIR = ".incoming"
# The update's own folders that can sit in the install folder.
UPDATE_DIRS = (PREVIOUS_DIR, FAILED_DIR, INCOMING_DIR, ".ensemble-previous", ".ensemble-failed")
# How long a new version has to answer, on the preflight port and then on the
# hub's own, before it counts as not starting.
SERVE_TIMEOUT_S = 120
# How often the helper renews the restart lease while it runs.
LEASE_BEAT_S = 20
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


# ---------- which asset ----------

def platform_key(platform: str = sys.platform, machine: str | None = None) -> str | None:
    """The release asset family this machine runs: ``windows-x64`` (Windows on
    Arm runs it too, emulated), ``macos-universal``, ``linux-x64``; None
    elsewhere (Linux on another processor runs from source)."""
    machine = (machine if machine is not None else _platform.machine()).lower()
    if platform == "win32":
        return "windows-x64" if machine in ("amd64", "x86_64", "x64", "arm64", "aarch64") else None
    if platform == "darwin":
        return "macos-universal"
    if platform.startswith("linux"):
        return "linux-x64" if machine in ("x86_64", "amd64") else None
    return None


def update_asset_name(version: str, key: str) -> str:
    """The archive an update downloads (the installer and the .dmg are for
    people): a zip, or on Linux the tarball, which keeps the program's
    executable bit."""
    if key.startswith("linux"):
        return f"Ensemble-{version}-{key}.tar.gz"
    return f"Ensemble-{version}-{key}.zip"


def is_linux(platform: str) -> bool:
    return platform.startswith("linux")


def pick_release(releases: list, current: str, key: str | None) -> dict | None:
    """The newest published, non-pre-release release newer than ``current``
    that carries this platform's update zip and the checksum file; None when
    there is none (or this platform has no asset family)."""
    if not key:
        return None
    best = None
    for rel in releases or []:
        if not isinstance(rel, dict) or rel.get("draft") or rel.get("prerelease"):
            continue
        tag = str(rel.get("tag_name") or "")
        parsed = app_version.parse_version(tag)
        if parsed is None or not app_version.is_newer(tag, current):
            continue
        version = tag[1:] if tag.startswith("v") else tag
        assets = {a.get("name"): a for a in rel.get("assets") or [] if isinstance(a, dict)}
        zip_asset = assets.get(update_asset_name(version, key))
        sums = assets.get(SUMS_NAME)
        if not zip_asset or not sums:
            continue
        if best is None or parsed > best[0]:
            best = (parsed, {
                "version": version, "tag": tag,
                "assetName": zip_asset["name"],
                "assetUrl": zip_asset.get("browser_download_url", ""),
                "size": int(zip_asset.get("size") or 0),
                "sumsUrl": sums.get("browser_download_url", ""),
                "name": str(rel.get("name") or tag)[:120],
                "url": rel.get("html_url", ""),
            })
    return best[1] if best else None


# ---------- checksums ----------

def parse_sums(text: str) -> dict[str, str]:
    """``sha256sum`` output (``<hex>  <name>``, ``*name`` for binary mode) as
    {name: lowercase hex}. Lines that are not that are skipped."""
    out: dict[str, str] = {}
    for line in (text or "").splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) != 2:
            continue
        digest, name = parts[0].lower(), parts[1].strip().lstrip("*")
        if len(digest) == 64 and all(c in "0123456789abcdef" for c in digest) and name:
            out[name] = digest
    return out


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_sha256(path: Path, expected: str | None) -> bool:
    """Whether ``path`` has the checksum the release lists. No listed checksum
    is a refusal, never a pass."""
    return bool(expected) and sha256_file(path) == expected.lower()


# ---------- the hub side ----------

def _get(url: str, timeout: float = 20) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT,
                                               "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def fetch_releases(repo: str = app_version.REPO, timeout: float = 15,
                   current: str = app_version.VERSION) -> list:
    # ENSEMBLE_RELEASES_URL: another list in the same shape (a rehearsal, a
    # fork), read as one page.
    feed = os.environ.get("ENSEMBLE_RELEASES_URL")
    if feed:
        return json.loads(_get(feed, timeout).decode("utf-8"))
    url = RELEASES_URL.format(repo=repo)
    out = Releases()
    for page in range(1, RELEASES_MAX_PAGES + 1):
        got = json.loads(_get(f"{url}&page={page}", timeout).decode("utf-8"))
        if not isinstance(got, list):
            raise ValueError("the release list is not a list")
        out.extend(got)
        # A short page is the last. A page with no release newer than the
        # running one ends it too; the order across pages is not trusted, so
        # a page that reaches the running version but still holds a newer one
        # does not.
        tags = [str(r.get("tag_name") or "") for r in got if isinstance(r, dict)]
        if len(got) < 100 or not any(app_version.parse_version(t) and app_version.is_newer(t, current)
                                     for t in tags):
            break
    else:
        # The cap, on a full page that still held newer releases: the count
        # of what is newer is a minimum.
        out.capped = True
    return out


RATE_LIMIT_WORDS = "GitHub is limiting update checks from this network for now"


def rate_limit_words(retry_at: float | None, now: float | None = None) -> str:
    """What a rate-limited check says, counted from now: the page may draw
    the hub's cached answer minutes later."""
    if not retry_at:
        return f"{RATE_LIMIT_WORDS}; try again later."
    now = time.time() if now is None else now
    minutes = max(1, -(-int(retry_at - now) // 60))
    return f"{RATE_LIMIT_WORDS}; try again in {minutes} minute{'s' if minutes != 1 else ''}."


def rate_limited(e: urllib.error.HTTPError, now: float | None = None) -> dict | None:
    """GitHub's limit on anonymous API calls (60 an hour from one address):
    {message, retryAt} (retryAt None when GitHub did not say); None for any
    other HTTP error. The app asks anonymously on purpose: a user's machine
    has no token to send."""
    if e.code not in (403, 429):
        return None
    headers = e.headers or {}
    remaining = str(headers.get("X-RateLimit-Remaining") or "").strip()
    try:
        body = e.read(2048).decode("utf-8", "replace").lower()
    except (OSError, ValueError, AttributeError, TypeError):
        body = ""
    if not (e.code == 429 or remaining == "0" or "rate limit" in body):
        return None
    now = time.time() if now is None else now
    retry_at = None
    try:
        retry_at = int(str(headers.get("X-RateLimit-Reset") or "").strip())
    except ValueError:
        try:
            retry_at = int(now) + int(str(headers.get("Retry-After") or "").strip())
        except ValueError:
            pass
    return {"message": rate_limit_words(retry_at, now), "retryAt": retry_at}


class Releases(list):
    """The fetched list; ``capped`` when the page cap cut it short."""
    capped = False


def check(current: str = app_version.VERSION, key: str | None = None, fetch=fetch_releases) -> dict:
    """What the update banner shows, in the shape of the git check: available,
    and which version."""
    key = key if key is not None else platform_key()
    if not key:
        return {"available": False, "reason": "no_release_for_platform", "kind": "release",
                "currentVersion": current}
    try:
        releases = fetch()
        rel = pick_release(releases, current, key)
    except urllib.error.HTTPError as e:
        limited = rate_limited(e)
        if limited is not None:
            return {"available": False, "reason": "rate_limited", "kind": "release",
                    "currentVersion": current, **limited}
        return {"available": False, "reason": f"error: {e.__class__.__name__}", "kind": "release",
                "currentVersion": current}
    except (OSError, ValueError, urllib.error.URLError) as e:
        return {"available": False, "reason": f"error: {e.__class__.__name__}", "kind": "release",
                "currentVersion": current}
    if not rel:
        return {"available": False, "kind": "release", "currentVersion": current}
    # What's new (#339): the notes of every newer release, from the same list.
    # Only those up to the one Install installs: a newer release with no build
    # for this platform is not what the dialog offers.
    # A release list in an odd shape (a body that is not text) drops the
    # notes, not the update: the dialog falls back to the release's name.
    try:
        notes = update_notes.release_notes(releases, current, upto=rel["version"])
    except (TypeError, ValueError, KeyError, AttributeError):
        notes = []
    try:
        message = update_notes.plain_title(str(rel.get("name") or ""))
    except (TypeError, ValueError):
        message = ""
    latest = next((n for n in notes if n["version"] == rel["version"]), None)
    return {"available": True, "kind": "release", "currentVersion": current,
            "latestVersion": rel["version"], "latestMessage": message,
            "release": rel, "latestId": rel["version"],
            "notes": notes[:update_notes.MAX_ITEMS], "more": max(0, len(notes) - update_notes.MAX_ITEMS),
            "updates": len(notes), "atLeast": bool(getattr(releases, "capped", False)),
            "latestDate": latest["at"] if latest else 0}


def download(url: str, dest: Path, timeout: float = 60) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as r, open(part, "wb") as f:
        shutil.copyfileobj(r, f, 1 << 20)
    os.replace(part, dest)
    return dest


def unpack(zip_path: Path, dest: Path, platform: str = sys.platform) -> Path:
    """Unpack an update archive into ``dest`` (emptied first); returns the app
    inside it (the ``Ensemble`` folder, or ``Ensemble.app``). A Mac bundle
    holds symlinks and executable bits zipfile drops, so ``ditto`` unpacks it;
    a Linux tarball keeps them, and its ``data`` filter refuses any entry that
    would land outside ``dest`` (or a device, or a link out of it)."""
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    if zip_path.name.endswith((".tar.gz", ".tgz")):
        with tarfile.open(zip_path, "r:gz") as t:
            try:
                t.extractall(dest, filter="data")
            except tarfile.FilterError as e:
                raise ValueError(f"unsafe entry in the update: {e}") from e
    elif platform == "darwin":
        subprocess.run(["ditto", "-x", "-k", str(zip_path), str(dest)], check=True,
                       capture_output=True, timeout=300)
    else:
        with zipfile.ZipFile(zip_path) as z:
            root = dest.resolve()
            for name in z.namelist():
                target = (dest / name).resolve()
                if target != root and root not in target.parents:
                    raise ValueError(f"unsafe path in the update: {name}")
            z.extractall(dest)
    return find_app(dest, platform)


def ready_mac_app(app: Path, run=subprocess.run) -> None:
    """Make a Mac update's bundle one Gatekeeper never stops: no quarantine
    attribute on any of it (a download through this updater gets none, but a
    zip that came another way may), and its ad-hoc signature intact. Raises
    ValueError when the signature does not verify: a broken one gives
    "Ensemble is damaged", with no way to open it."""
    run(["xattr", "-dr", "com.apple.quarantine", str(app)], capture_output=True, timeout=120)
    left = run(["xattr", "-r", str(app)], capture_output=True, timeout=120)
    # An xattr that cannot list the attributes proves nothing: refused too.
    if left.returncode != 0 or b"com.apple.quarantine" in (left.stdout or b""):
        raise ValueError(f"could not make sure {app.name} carries no quarantine attribute; not installed")
    sig = run(["codesign", "--verify", "--deep", "--strict", str(app)], capture_output=True, timeout=300)
    if sig.returncode != 0:
        why = (sig.stderr or b"").decode("utf-8", "replace").strip().splitlines()
        raise ValueError(f"the signature of {app.name} does not verify"
                         + (f": {why[-1]}" if why else "") + "; not installed")


def find_app(folder: Path, platform: str = sys.platform) -> Path:
    if platform == "darwin":
        for p in [folder / "Ensemble.app", *folder.glob("*.app")]:
            if (p / "Contents" / "MacOS").is_dir():
                return p
    else:
        program = program_name(platform)
        for p in [folder / "Ensemble", folder]:
            if (p / program).is_file():
                return p
    raise FileNotFoundError(f"no Ensemble app in {folder}")


# What a Windows build puts next to nothing else: the program and its folder.
WINDOWS_APP_NAMES = ("Ensemble.exe", "_internal")
# The same for the Linux build, whose program has no extension.
LINUX_APP_NAMES = ("Ensemble", "_internal")


def program_name(platform: str = sys.platform) -> str:
    """The program in a one-folder (Windows or Linux) build."""
    return "Ensemble" if is_linux(platform) else "Ensemble.exe"


def own_names(platform: str = sys.platform) -> tuple[str, ...]:
    """A one-folder build's own entries, moved out even when a new build has
    dropped one; none for a Mac bundle (it is one entry)."""
    if platform == "darwin":
        return ()
    return LINUX_APP_NAMES if is_linux(platform) else WINDOWS_APP_NAMES


def app_entries(app: Path, platform: str = sys.platform) -> tuple[Path, list[str]]:
    """(the folder the swap happens in, the names in it that are the app).
    Windows: the install folder; its app is Ensemble.exe, _internal and
    whatever else a build puts there, but not the installer's uninstaller or
    the update's own folders. Mac: the folder holding the bundle, and the
    bundle."""
    if platform == "darwin":
        return app.parent, [app.name]
    skip = UPDATE_DIRS
    return app, sorted(p.name for p in app.iterdir()
                       if p.name not in skip and not p.name.lower().startswith("unins"))


def old_names(folder: Path, new_names: list[str], platform: str = sys.platform) -> list[str]:
    """What the swap moves out of ``folder``: what the new app replaces, and
    the app's own entries even when a new build has dropped one."""
    keep = set(new_names) | set(own_names(platform))
    return sorted(n for n in keep if (folder / n).exists())


def exe_in(app: Path, platform: str = sys.platform) -> Path:
    if platform == "darwin":
        return app / "Contents" / "MacOS" / "Ensemble"
    return app / program_name(platform)


def stage(rel: dict, update_dir: Path, platform: str = sys.platform, get=_get,
          fetch=download, ready=ready_mac_app) -> Path:
    """Download, check and unpack ``rel`` (from ``pick_release``) under
    ``update_dir``; returns the new app. Raises ValueError on a checksum that
    does not match, or a Mac bundle whose signature does not verify, and the
    download is deleted."""
    work = update_dir / rel["version"]
    zip_path = update_dir / rel["assetName"]
    sums = parse_sums(get(rel["sumsUrl"]).decode("utf-8", "replace"))
    fetch(rel["assetUrl"], zip_path)
    try:
        if not verify_sha256(zip_path, sums.get(rel["assetName"])):
            raise ValueError(f"checksum of {rel['assetName']} does not match {SUMS_NAME}; not installed")
        app = unpack(zip_path, work, platform)
        if platform == "darwin":
            ready(app)
        return app
    finally:
        zip_path.unlink(missing_ok=True)


def copy_helper(app: Path, update_dir: Path, platform: str = sys.platform) -> Path:
    """A copy of the running app to run the helper from; returns its program."""
    dest = update_dir / "helper"
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True, exist_ok=True)
    if platform == "darwin":
        target = dest / app.name
        subprocess.run(["ditto", str(app), str(target)], check=True, capture_output=True, timeout=300)
    else:
        target = dest / app.name
        shutil.copytree(app, target, symlinks=True,
                        ignore=shutil.ignore_patterns(*UPDATE_DIRS, "unins*"))
    return exe_in(target, platform)


# ---------- the swap ----------

def same_volume(a: Path, b: Path) -> bool:
    """Whether a rename from ``a`` into ``b`` (or the nearest existing parent of
    each) stays on one volume."""
    def dev(p: Path) -> int | None:
        for q in (p, *p.parents):
            try:
                return os.stat(q).st_dev
            except OSError:
                continue
        return None
    da, db = dev(a), dev(b)
    return da is not None and da == db


def _move(src: Path, dst: Path, tries: int = 30, wait: float = 1.0) -> None:
    """Rename, retrying: on Windows a hook an agent started a moment ago can hold
    the program open for a little while. Only ever a rename: all or nothing,
    never a copy then a delete (which, on a locked file, deletes half the app),
    and never into something already there."""
    if os.path.lexists(dst):
        raise FileExistsError(f"{dst} is already there; not moving {src} into it")
    for i in range(tries):
        try:
            os.rename(src, dst)
            return
        except FileExistsError:
            raise
        except OSError:
            if i == tries - 1:
                raise
            time.sleep(wait)


def bring_near(new_from: Path, new_names: list[str], folder: Path) -> Path:
    """The new entries on the same volume as ``folder``, so the swap can rename
    them in: ``new_from`` itself when it already is, else a copy next to the
    app (made while the hub still runs, so a slow copy stops nothing)."""
    if same_volume(new_from, folder):
        return new_from
    near = folder / INCOMING_DIR
    if near.exists():
        shutil.rmtree(near)
    near.mkdir(parents=True)
    for n in new_names:
        src = new_from / n
        if src.is_dir():
            shutil.copytree(src, near / n, symlinks=True)
        else:
            shutil.copy2(src, near / n)
    return near


def swap_in(folder: Path, names: list[str], new_from: Path, new_names: list[str],
            prev: Path, tries: int = 30, wait: float = 1.0) -> None:
    """Move the old app's ``names`` from ``folder`` into ``prev`` (emptied
    first), then the new app's ``new_names`` from ``new_from`` into ``folder``.
    On a failure part-way, what moved is moved back and the error raised: the
    old app stays where it was."""
    if prev.exists():
        shutil.rmtree(prev)
    prev.mkdir(parents=True)
    moved_old: list[str] = []
    moved_new: list[str] = []
    try:
        for n in names:
            _move(folder / n, prev / n, tries, wait)
            moved_old.append(n)
        for n in new_names:
            _move(new_from / n, folder / n, tries, wait)
            moved_new.append(n)
    except OSError:
        for n in reversed(moved_new):
            _move(folder / n, new_from / n, tries, wait)
        for n in reversed(moved_old):
            _move(prev / n, folder / n, tries, wait)
        raise


def swap_back(folder: Path, new_names: list[str], prev: Path, failed: Path,
              tries: int = 30, wait: float = 1.0) -> None:
    """Undo ``swap_in``: the new entries out of ``folder`` into ``failed``,
    the old ones back from ``prev``."""
    if failed.exists():
        shutil.rmtree(failed, ignore_errors=True)
    failed.mkdir(parents=True, exist_ok=True)
    for n in new_names:
        if os.path.lexists(folder / n):
            _move(folder / n, failed / n, tries, wait)
    for p in sorted(prev.iterdir()):
        _move(p, folder / p.name, tries, wait)


def decide(served: dict | None, expected_version: str) -> str:
    """After the swap: ``keep`` when the hub on the port serves the new
    version, else ``rollback``."""
    if served and str(served.get("version") or "") == expected_version:
        return "keep"
    return "rollback"


# ---------- the helper ----------

def _served(port: int, timeout: float = 3) -> dict | None:
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/version")
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except (OSError, ValueError, urllib.error.URLError):
        return None


def _served_started(port: int, timeout: float = 3) -> dict | None:
    """``_served`` once the hub is past its start-up steps (ED-227): it
    answers /api/version before them, so a version whose step fails would
    otherwise pass. A hub from before /api/health (404) counts as started."""
    got = _served(port, timeout)
    if not got:
        return None
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/health")
        with urllib.request.urlopen(req, timeout=timeout) as r:
            if json.loads(r.read().decode("utf-8")).get("phase") == "starting":
                return None
    except urllib.error.HTTPError as e:
        if e.code != 404:
            return None
    except (OSError, ValueError, AttributeError):
        return None
    return got


def wait_served(port: int, version: str | None, timeout: float, renew=lambda: None,
                served=_served_started) -> dict | None:
    """The first /api/version answer on ``port`` (of ``version``, when given)
    within ``timeout`` seconds; None if none."""
    end = time.time() + timeout
    while time.time() < end:
        got = served(port)
        if got and (version is None or got.get("version") == version):
            return got
        renew()
        time.sleep(1)
    return None


def _post(port: int, path: str, body: dict, timeout: float = 60) -> dict:
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method="POST",
                                 data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json; charset=utf-8"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8") or "{}")


def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) != 0


def _spare_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _kill(pid: int) -> None:
    if not pid:
        return
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True,
                       creationflags=_NO_WINDOW, timeout=30)
    else:
        try:
            os.kill(pid, 15)
        except OSError:
            pass


def _wait_exit(proc: subprocess.Popen, timeout: float = 30) -> None:
    try:
        proc.wait(timeout)
    except subprocess.TimeoutExpired:
        pass


def _start(exe: Path, args: list[str], log: Path | None = None,
           env: dict | None = None) -> subprocess.Popen:
    """The app, detached, with no window."""
    kw: dict = {"stdin": subprocess.DEVNULL, "close_fds": True, "cwd": str(exe.parent), "env": env}
    if sys.platform == "win32":
        kw["creationflags"] = _NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kw["start_new_session"] = True
    out = open(log, "ab") if log else subprocess.DEVNULL
    try:
        return subprocess.Popen([str(exe), *args], stdout=out, stderr=subprocess.STDOUT, **kw)
    finally:
        if log:
            out.close()


def renew_lease(path: str | None, lease_id: str | None) -> None:
    """Keep the hub's restart lease alive while an update runs (see
    dashboard._take_restart_lease): the hub while it downloads, the helper
    after."""
    if not path:
        return
    # In place, through the one handle it read the id from: a lease dropped
    # meanwhile (by the helper, another process) is not created again, and a
    # lease another restart took since is not overwritten.
    try:
        with open(path, "r+", encoding="utf-8") as f:
            lease = json.loads(f.read())
            if lease.get("id") == lease_id:
                lease["at"] = time.time()
                f.seek(0)
                f.write(json.dumps(lease))
                f.truncate()
    except (OSError, ValueError):
        pass


def drop_lease_file(path: str | None, lease_id: str | None) -> None:
    """Remove the lease at ``path`` if it is still ``lease_id``. A renewal
    that has it open (Windows refuses the unlink then) or is half way through
    its write is waited for, briefly."""
    if not path:
        return
    for _ in range(40):
        try:
            if json.loads(Path(path).read_text(encoding="utf-8")).get("id") == lease_id:
                Path(path).unlink()
            return
        except (PermissionError, ValueError):
            time.sleep(0.05)
        except OSError:
            return


def _pid_alive(pid: int) -> bool:
    if not pid:
        return False
    if sys.platform == "win32":
        import ctypes
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, pid)        # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        try:
            code = ctypes.c_ulong()
            return bool(k32.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == 259
        finally:
            k32.CloseHandle(h)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


RESTORE_TIMEOUT_S = 600


def restore_line(res: dict) -> str:
    """How a restore went, from /api/restart/restore's answer: how many of
    the snapshot's rooms run again, and which do not."""
    rooms = res.get("rooms") or []
    running = [r for r in rooms if str(r.get("outcome", "")).startswith(("brought back",
                                                                          "already running"))]
    rest = [r for r in rooms if r not in running]
    line = f"{len(rooms)} in the snapshot, {len(running)} running again"
    if rest:
        line += ", not: " + "; ".join(f"{r.get('roomId')} ({r.get('outcome')})" for r in rest)
    elif res.get("note") and not rooms:
        line += f" ({res['note']})"
    return line


class Helper:
    """One update, from a plan the hub wrote (``dashboard.update_plan``)."""

    def __init__(self, plan: dict):
        self.plan = plan
        self.port = int(plan["port"])
        self.log_path = Path(plan["log"])
        self.platform = plan.get("platform", sys.platform)
        self.started: subprocess.Popen | None = None    # the hub this helper last started
        self.unmanaged = ""     # why the last start was outside the hub's systemd unit
        self.ready_mac_app = ready_mac_app
        self.new_host_version = ""
        self.keep_agents = False
        self.external_drain = False
        self.pinned_host = None

    def cancel_external_drain(self) -> None:
        if not self.external_drain:
            return
        try:
            _post(self.port, "/api/restart/external-cancel",
                  {"lease": self.plan.get("leaseId", "")})
            self.external_drain = False
        except (OSError, ValueError, urllib.error.URLError) as exc:
            self.log(f"external drain could not be cancelled: {exc}")

    def stop_pty_host(self) -> bool:
        from backends import ptyhost
        state = Path(self.plan["leasePath"]).parent
        stopped = ptyhost.stop(state, expected=self.pinned_host)
        self.log(f"classic PTY host stop after hub exit: {stopped}")
        return stopped

    def log(self, msg: str) -> None:
        line = f"{time.strftime('%Y-%m-%dT%H:%M:%S')} [update] {msg}\n"
        try:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write(line)
        except OSError:
            pass

    def renew(self) -> None:
        renew_lease(self.plan.get("leasePath"), self.plan.get("leaseId"))

    def drop_lease(self) -> None:
        self.stop_heartbeat()   # no renewal of ours is under way to write it back
        drop_lease_file(self.plan.get("leasePath"), self.plan.get("leaseId"))

    def stop_heartbeat(self) -> None:
        beat = getattr(self, "_beat", None)
        if beat is None:
            return
        beat[0].set()
        if beat[1] is not threading.current_thread():
            beat[1].join(10)

    def record(self, **result) -> dict:
        # A start outside the hub's systemd unit (start_hub's fallback) is
        # said in the result the page shows: on its own (the toast after a
        # done or rolled-back update) and after any reason of its own (the
        # dialog's failure line).
        if getattr(self, "unmanaged", ""):
            first = str(result.get("reason") or "").rstrip(" .")
            result["reason"] = f"{first}. {self.unmanaged}" if first else self.unmanaged
            result["unmanaged"] = self.unmanaged
        result = {"at": time.time(), "from": self.plan.get("fromVersion"),
                  "to": self.plan.get("toVersion"), "log": str(self.log_path), **result}
        try:
            out = Path(self.plan["resultPath"])
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(result, indent=1), encoding="utf-8")
        except (OSError, KeyError):
            pass
        self.log(f"result: {json.dumps(result)}")
        return result

    # The hub's service, if one runs it: launchd on a Mac (the LaunchAgent
    # would start the old app again the moment it stops), the systemd user
    # unit on Linux (the installer's ensemble.service: stopping it is the
    # only stop that does not count as a failure it restarts). On Windows the
    # app starts at sign-in from the Run key, which supervises nothing.
    def _unit(self) -> dict | None:
        unit = self.plan.get("systemd")
        return unit if isinstance(unit, dict) and unit.get("unit") else None

    def stop_service(self) -> bool:
        unit = self._unit()
        if unit:
            import restart_helper
            r = restart_helper.systemctl("stop", unit["unit"], log=self.log)
            self.log(f"systemctl --user stop {unit['unit']}: {r.returncode}")
            return True
        svc = self.plan.get("launchd")
        if not svc:
            return False
        r = subprocess.run(["launchctl", "bootout", svc["target"]], capture_output=True, timeout=60)
        self.log(f"launchctl bootout {svc['target']}: {r.returncode}")
        return True

    def start_unit(self, unit: dict) -> bool:
        """Start the hub's (installed, not transient) unit again: its
        ExecStart is the program in place, the new one after a swap."""
        import restart_helper
        for attempt in range(2):
            r = restart_helper.systemctl("start", unit["unit"], log=self.log)
            self.log(f"systemctl --user start {unit['unit']}"
                     f"{' (after reset-failed)' if attempt else ''}: {r.returncode}")
            if r.returncode == 0:
                return True
            # A unit left failed (a crash on the way down) starts once that is cleared.
            restart_helper.systemctl("reset-failed", unit["unit"], log=self.log)
        return False

    def start_hub(self, exe: Path, via_service: bool) -> None:
        self.unmanaged = ""     # this start's own: a rollback's start after a failed one says its own
        unit = self._unit()
        if via_service and unit and not unit.get("transient"):
            if self.start_unit(unit):
                return
            self.unmanaged = (f"Its systemd service ({unit['unit']}) did not start, so Ensemble was "
                              "started without it and will not restart by itself if it stops.")
        elif via_service and unit:
            # A transient unit (systemd-run) is gone once stopped: made again
            # under its name, running this program, as restart_helper does.
            import restart_helper
            env = {k: v for k, v in os.environ.items() if k != "XPC_SERVICE_NAME"}
            if restart_helper.systemd_run(unit["unit"], exe.parent, env,
                                          [str(exe), *(self.plan.get("args") or [])], self.log):
                return
            self.unmanaged = (f"Its systemd unit ({unit['unit']}) could not be made again, so Ensemble "
                              "was started without it and will not restart by itself if it stops.")
        svc = self.plan.get("launchd")
        if via_service and svc and svc.get("plistIsApp", True):
            r = subprocess.run(["launchctl", "bootstrap", svc["domain"], svc["plist"]],
                               capture_output=True, timeout=60)
            self.log(f"launchctl bootstrap {svc['plist']}: {r.returncode}")
            if r.returncode == 0:
                return
        # Not started by launchd: its job name must not reach the hub, or the
        # next update would think launchd runs it.
        env = {k: v for k, v in os.environ.items() if k != "XPC_SERVICE_NAME"}
        self.started = _start(exe, list(self.plan.get("args") or []), env=env)
        self.log(f"started {exe} {' '.join(self.plan.get('args') or [])} (pid {self.started.pid})")

    def _gone(self, pid: int) -> bool:
        return not _pid_alive(pid) and _port_free(self.port)

    def guard_unit(self) -> bool:
        """Under a systemd unit, a project's long-running process in its
        cgroup is moved out before anything is drained or stopped, as a
        restart does (restart_helper.guard). False: one could not be, so the
        update must leave the hub running untouched."""
        if not self._unit():
            return True
        import restart_helper
        if restart_helper.guard(self.plan, self.log):
            return True
        self.log("a project's long-running process could not be moved out of the "
                 "hub's unit; the hub is left running")
        return False

    def stop_hub(self) -> tuple[bool, bool]:
        """(via launchd, stopped): stopped only when the old hub's process is
        gone and its port free, so nothing of the old app is still open."""
        via_service = self.stop_service()
        pid = int(self.plan.get("hubPid") or 0)
        for attempt in range(2):
            _kill(pid)
            for _ in range(30):
                if self._gone(pid):
                    return via_service, True
                self.renew()
                time.sleep(1)
            self.log(f"the hub (pid {pid}) has not stopped yet" + ("; again" if not attempt else ""))
        return via_service, False

    def preflight(self, new_exe: Path) -> bool:
        port = _spare_port()
        # --background: the try opens no browser tab.
        proc = _start(new_exe, ["--port", str(port), "--background", "--log", str(self.plan["preflightLog"])],
                      env=dict(os.environ, ENSEMBLE_PTY_PREFLIGHT="1"))
        try:
            got = wait_served(port, self.plan["toVersion"], SERVE_TIMEOUT_S, self.renew)
            self.new_host_version = (got or {}).get("ptyHostVersion", "")
        finally:
            try:
                _post(port, "/api/restart/host-stop", {"lease": self.plan.get("leaseId", "")}, timeout=10)
            except (OSError, ValueError, urllib.error.URLError):
                pass
            _kill(proc.pid)
            _wait_exit(proc)
        self.log(f"preflight of {self.plan['toVersion']} on port {port}: {'passed' if got else 'FAILED'}")
        return got is not None

    def restore_rooms(self) -> None:
        # A room takes a few seconds to come back: 24 of them outlast _post's
        # default minute, and a timeout here said nothing of how it went.
        try:
            res = _post(self.port, "/api/restart/restore", {"lease": self.plan.get("leaseId", "")},
                        timeout=RESTORE_TIMEOUT_S)
        except (OSError, ValueError, urllib.error.URLError) as e:
            self.log(f"rooms: the restore did not answer ({e}); the hub brings back what it "
                     f"lists by itself")
            return
        self.log(f"rooms: {restore_line(res)}")

    def run(self) -> dict:
        """The update, with the lease renewed every 20 s throughout (a long
        copy or swap holds it as the hub's download did)."""
        done = threading.Event()

        def beat() -> None:
            while not done.wait(LEASE_BEAT_S):
                self.renew()
        self._beat = (done, threading.Thread(target=beat, daemon=True))
        self._beat[1].start()
        try:
            return self._run()
        finally:
            self.stop_heartbeat()

    def _run(self) -> dict:
        new_app = Path(self.plan["newApp"])
        cur_app = Path(self.plan["app"])
        new_from, new_names = app_entries(new_app, self.platform)
        if self.platform != "darwin":
            new_from = new_app
        folder = cur_app.parent if self.platform == "darwin" else cur_app
        names = old_names(folder, new_names, self.platform)
        prev, failed = Path(self.plan["previousDir"]), Path(self.plan["failedDir"])
        if not same_volume(prev.parent, folder):
            # The old app only ever moves by a rename: keep it beside itself.
            prev, failed = folder / ".ensemble-previous", folder / ".ensemble-failed"
        self.log(f"=== update {self.plan.get('fromVersion')} -> {self.plan.get('toVersion')} "
                 f"of {cur_app} on port {self.port} ===")
        if not self.preflight(exe_in(new_app, self.platform)):
            self.drop_lease()
            return self.record(ok=False, stage="preflight",
                               reason="the new version did not start; nothing was changed")
        try:
            new_from = bring_near(new_from, new_names, folder)
            if self.platform == "darwin":
                # What is swapped in, the staged bundle or its copy next to
                # the app: unquarantined, its signature intact.
                for n in new_names:
                    self.ready_mac_app(new_from / n)
        except (OSError, ValueError, subprocess.SubprocessError) as e:
            self.drop_lease()
            return self.record(ok=False, stage="copy", reason="could not copy the new version "
                               f"next to the app; nothing was changed: {e}")
        try:
            return self._swap_and_start(cur_app, folder, names, new_from, new_names, prev, failed)
        except Exception as e:      # noqa: BLE001 — whatever happens, leave an app serving
            self.log(f"unexpected: {e!r}")
            self.cancel_external_drain()
            try:
                self.ensure_serving(cur_app, prev, False)
            except Exception as e2:     # noqa: BLE001 — the result is still recorded
                self.log(f"could not start any app: {e2!r}")
            return self.record(ok=False, stage="error", reason=str(e), previous=str(prev))

    def _swap_and_start(self, cur_app: Path, folder: Path, names: list[str], new_from: Path,
                        new_names: list[str], prev: Path, failed: Path) -> dict:
        if not self.guard_unit():
            # Before the drain: no agent is paused for an update that cannot happen.
            self.drop_lease()
            return self.record(ok=False, stage="guard",
                               reason="a project's long-running process could not be moved out of "
                                      "the hub's systemd unit, so stopping the hub would kill it; "
                                      "the hub is left running and nothing was changed")
        self.keep_agents = bool(self.plan.get("ptyHostVersion") and
                                self.plan["ptyHostVersion"] == self.new_host_version)
        self.log("mode: " + ("hub only; agents keep running" if self.keep_agents
                             else "classic drain and resume; PTY host changed"))
        if not self.keep_agents:
            if "ptyHostVersion" in self.plan:
                try:
                    _post(self.port, "/api/restart/external-drain", {"lease": self.plan.get("leaseId", "")})
                    self.external_drain = True
                    deadline = time.time() + 30 * 60
                    while time.time() < deadline:
                        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/api/restart/drain",
                                                    timeout=10) as resp:
                            state = json.loads(resp.read().decode("utf-8"))
                        if state.get("state") == "restarting" and state.get("external"):
                            break
                        time.sleep(2)
                    else:
                        raise RuntimeError("agents did not reach the external update drain")
                except (OSError, ValueError, urllib.error.URLError) as e:
                    raise RuntimeError(f"could not drain agents for the PTY host change: {e}") from e
            try:
                for attempt in range(3):
                    try:
                        snap = _post(self.port, "/api/restart/snapshot",
                                     {"lease": self.plan.get("leaseId", "")}, timeout=180)
                        if not snap.get("ok"):
                            raise ValueError("snapshot was not confirmed")
                        break
                    except (OSError, ValueError, urllib.error.URLError):
                        if attempt == 2:
                            raise
                        time.sleep(1)
                self.log(f"snapshot: {len(snap.get('rooms') or [])} room(s)")
                if "ptyHostVersion" in self.plan:
                    from backends import ptyhost
                    self.pinned_host = ptyhost.descriptor(Path(self.plan["leasePath"]).parent)
                    if self.pinned_host is None:
                        if self.plan.get("ptyHostVersion"):
                            raise ValueError("old PTY host identity is missing")
                        self.pinned_host = {"absent": True}
            except (OSError, ValueError, urllib.error.URLError) as e:
                self.cancel_external_drain()
                raise RuntimeError(f"snapshot failed: {e}") from e
        else:
            try:
                _post(self.port, "/api/restart/prepare", {"lease": self.plan.get("leaseId", "")})
            except (OSError, ValueError, urllib.error.URLError) as e:
                self.log(f"warm cache preparation failed: {e}")
        via_service, stopped = self.stop_hub()
        if not stopped:
            # Its files are still open: a swap now would fail half-way. Leave it.
            self.ensure_serving(cur_app, prev, via_service)
            if not self.keep_agents:
                self.cancel_external_drain()
                self.restore_rooms()
            # The old hub runs on: no update is under way any more, and it
            # retires the snapshot once the lease is gone.
            self.drop_lease()
            return self.record(ok=False, stage="stop",
                               reason="the running hub did not stop; nothing was changed")
        if not self.keep_agents and "ptyHostVersion" in self.plan:
            try:
                host_stopped = self.stop_pty_host()
            except Exception as exc:
                self.log(f"PTY host stop failed: {exc}")
                host_stopped = False
            if not host_stopped:
                from backends import ptyhost
                self.log("PTY host did not stop cleanly; force-killing pinned process tree")
                try:
                    forced = ptyhost.force_stop(self.pinned_host)
                except Exception as exc:
                    self.log(f"pinned PTY host force-stop failed: {exc}")
                    forced = False
                self.log(f"pinned PTY host force-stop confirmed: {forced}; continuing hub update")
        try:
            swap_in(folder, names, new_from, new_names, prev)
        except OSError as e:
            self.log(f"swap failed, the old version stays: {e}")
            self.ensure_serving(cur_app, prev, via_service)
            if not self.keep_agents:
                self.restore_rooms()
            return self.record(ok=False, stage="swap", reason=str(e))
        self.log(f"swapped in the new version; the old one is in {prev}")
        if new_from.name == INCOMING_DIR:
            shutil.rmtree(new_from, ignore_errors=True)
        served = None
        if self._try_start(exe_in(cur_app, self.platform), via_service):
            served = wait_served(self.port, self.plan["toVersion"], SERVE_TIMEOUT_S, self.renew)
        if decide(served, self.plan["toVersion"]) == "keep":
            if not self.keep_agents:
                self.restore_rooms()
            return self.record(ok=True, stage="done")
        self.log("the new version did not serve: rolling back")
        self.stop_hub_after_failed_start()
        try:
            swap_back(folder, new_names, prev, failed)
        except OSError as e:
            self.log(f"rollback failed: {e}")
            back = self.ensure_serving(cur_app, prev, via_service)
            self.restore_rooms()
            return self.record(ok=False, stage="rollback-failed", rolledBack=False,
                               oldServes=bool(back), previous=str(prev),
                               reason="the new version did not serve and putting the old one "
                                      f"back failed ({e}); the old version is in {prev}")
        back = self.ensure_serving(cur_app, prev, via_service)
        if not self.keep_agents:
            self.restore_rooms()
        return self.record(ok=False, stage="rollback", rolledBack=True, oldServes=bool(back),
                           reason="the new version did not serve on the hub's port")

    def ensure_serving(self, cur_app: Path, prev: Path, via_service: bool) -> dict | None:
        """Something on the hub's port, whatever state the swap was left in:
        the app in place if it is whole, else the old one where it was moved."""
        got = _served(self.port)
        if got:
            return got
        old_in_prev = prev / cur_app.name if self.platform == "darwin" else prev
        in_place = exe_in(cur_app, self.platform)
        for exe in (in_place, exe_in(old_in_prev, self.platform)):
            if not exe.is_file() or not self._try_start(exe, via_service and exe == in_place):
                continue
            got = wait_served(self.port, None, SERVE_TIMEOUT_S, self.renew)
            if got:
                return got
            self.stop_hub_after_failed_start()
        return None

    def _try_start(self, exe: Path, via_service: bool) -> bool:
        """start_hub, False when the program cannot even be started (a broken
        or half-written executable raises)."""
        try:
            self.start_hub(exe, via_service)
            return True
        except (OSError, subprocess.SubprocessError, ValueError) as e:
            self.log(f"could not start {exe}: {e!r}")
            return False

    def stop_hub_after_failed_start(self) -> None:
        """Stop a hub this helper started that did not serve: by its own pid
        (one that hangs never answers /api/version), and whatever answers."""
        self.stop_service()
        if self.started is not None:
            _kill(self.started.pid)
            _wait_exit(self.started)
        pid = (_served(self.port) or {}).get("pid")
        if pid:
            _kill(int(pid))
        for _ in range(30):
            if _port_free(self.port) and (self.started is None or self.started.poll() is not None):
                return
            self.renew()
            time.sleep(1)


def apply(plan_path: str) -> int:
    """The helper's entry: ``Ensemble --run app_update apply <plan.json>``."""
    plan = json.loads(Path(plan_path).read_text(encoding="utf-8"))
    Path(plan_path).unlink(missing_ok=True)
    # Started outside the hub (WMI on Windows) with the user's default
    # environment: take the hub's, which the hub that comes back inherits.
    os.environ.update({k: str(v) for k, v in (plan.get("env") or {}).items()})
    result = Helper(plan).run()
    return 0 if result.get("ok") else 1


def main(argv: list[str]) -> int:
    if len(argv) >= 3 and argv[1] == "apply":
        return apply(argv[2])
    print("usage: app_update apply <plan.json>", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
