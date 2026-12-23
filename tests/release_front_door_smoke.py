"""The built app with the front door on: its pages and endpoints answer, and
answer as they do with it off.

    python tests/release_front_door_smoke.py --exe dist/Ensemble/Ensemble

Starts the program twice on one throwaway home: with ``"frontDoor": true`` in
the settings, then with ENSEMBLE_FRONT_DOOR=0 over that setting (the undo). No
real home, no port 8765. Needs only the standard library (the release Action
runs it on Windows, macOS and Linux).
"""
from __future__ import annotations

import argparse
import contextlib
import http.client
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from release_update_e2e import Hub, spare_port, step, stop_own_hub, wait  # noqa: E402

import app_version  # noqa: E402

# (path, status). The last two are sent as they come, the rest as one answer.
GETS = [
    ("/api/health", 200), ("/api/metrics", 200), ("/api/changes", 200),
    ("/", 200), ("/session", 200), ("/fileview", 200),
    ("/static/vendor/xterm/xterm.min.js", 200), ("/static/hub-line.js", 200),
    ("/api/version", 200), ("/api/config", 200), ("/api/settings", 200), ("/api/projects", 200),
    ("/api/sessions", 200), ("/api/platform", 200), ("/api/notify", 200),
    ("/no-such-page", 404), ("/api/pty/stream?id=none", 404),
]


def ask(port: int, method: str, path: str, conn=None) -> tuple:
    """(status, content type, body), on ``conn`` when given (kept alive)."""
    c = conn or http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    try:
        c.request(method, path)
        r = c.getresponse()
        return r.status, r.getheader("Content-Type"), r.read()
    finally:
        if conn is None:
            c.close()


def live_line(hub: Hub) -> None:
    """/api/events: its first message, then one for a change made meanwhile."""
    c = http.client.HTTPConnection("127.0.0.1", hub.port, timeout=30)
    try:
        c.request("GET", "/api/events")
        r = c.getresponse()
        kind = r.getheader("Content-Type")
        if (r.status, kind) != (200, "text/event-stream"):
            raise RuntimeError(f"/api/events: {r.status} {kind}")
        if b"data:" not in r.read1(65536):
            raise RuntimeError("/api/events: no first message")
        hub.post("/api/projects/new", {"name": f"Live line {time.time_ns()}"})
        if b"data:" not in r.read1(65536):
            raise RuntimeError("/api/events: a change was not told")
        r.close()
    finally:
        c.close()


def download(hub: Hub) -> tuple:
    """A project's file, whole: more than the front door holds at once."""
    data = os.urandom(1 << 20) * 3
    made = hub.post("/api/projects/new", {"name": f"Download {time.time_ns()}"})["project"]
    file = Path(made["path"]) / "big.bin"
    file.write_bytes(data)
    got = ask(hub.port, "GET", "/api/file/download?" + urllib.parse.urlencode({"path": str(file)}))
    if got[0] != 200 or got[2] != data:
        raise RuntimeError(f"the download: {got[0]}, {len(got[2])} bytes of {len(data)}")
    return got[:2]


def endpoints(port: int) -> dict:
    got, conn = {}, http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    try:
        for path, status in GETS:
            began = time.monotonic()
            answer = ask(port, "GET", path, conn)
            print(f"  {answer[0]} {path} {len(answer[2])} bytes "
                  f"{(time.monotonic() - began) * 1000:.0f} ms", flush=True)
            if answer[0] != status or not answer[2]:
                raise RuntimeError(f"GET {path}: {answer[0]}, {len(answer[2])} bytes; expected {status}")
            got[path] = answer[:2]
    finally:
        conn.close()
    got["HEAD /"] = ask(port, "HEAD", "/")[:2]
    return got


def run(exe: Path, home: Path, on: bool) -> dict:
    name = "front door on" if on else "front door off"
    port = spare_port()
    hub = Hub(port)
    env = dict(os.environ, HOME=str(home), USERPROFILE=str(home), ENSEMBLE_NO_DIALOG="1")
    env.pop("ENSEMBLE_FRONT_DOOR", None)
    if not on:
        env["ENSEMBLE_FRONT_DOOR"] = "0"
    log = home / f"output-{'on' if on else 'off'}.log"
    with log.open("wb") as output:
        proc = subprocess.Popen([str(exe), "--background", "--port", str(port)], env=env, cwd=exe.parent,
                                stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT)
    threading.Thread(target=proc.wait, daemon=True).start()
    try:
        # /api/version answers while the hub starts; /api/config once it has.
        config = step(f"{name}: the app starts", lambda: wait("hub", lambda: hub.get("/api/config"), 90))
        if Path(config["stateDir"]).resolve() != (home / ".ensemble").resolve():
            raise RuntimeError(f"hub state escaped the throwaway home: {config['stateDir']}")
        version = hub.get("/api/version")
        if version.get("version") != app_version.VERSION or not version.get("packaged"):
            raise RuntimeError(f"not this build: {version}")
        door = hub.get("/api/health")["frontDoor"]
        print(f"  frontDoor: {json.dumps(door)}", flush=True)
        if door["on"] is not on or door["error"] or door["missing"]:
            raise RuntimeError(f"{name}, but the hub says {door}")
        got = step(f"{name}: pages and endpoints", lambda: endpoints(port))
        got["download"] = step(f"{name}: a download", lambda: download(hub))
        step(f"{name}: the live line", lambda: live_line(hub))
        # Still the front door after all that: it did not fall back.
        if hub.get("/api/health")["frontDoor"] != door:
            raise RuntimeError("the front door stopped while it was asked")
        return got
    except BaseException:
        for path in (log, home / ".ensemble" / "logs" / "ensemble.log", home / "Library" / "Logs" / "ensemble.log"):
            if path.exists():
                print(f"DIAGNOSTIC {path.name}:\n" + "\n".join(
                    path.read_text(encoding="utf-8", errors="replace").splitlines()[-40:]), flush=True)
        raise
    finally:
        stop_own_hub(hub, home, proc, exe, env)
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(30)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--exe", type=Path, required=True, help="the built program")
    exe = ap.parse_args().exe.resolve()
    with tempfile.TemporaryDirectory(prefix="ensemble-front-door-", ignore_cleanup_errors=True) as tmp:
        home = Path(tmp).resolve()
        (home / ".ensemble").mkdir()
        (home / ".ensemble" / "settings.json").write_text('{"frontDoor": true}', encoding="utf-8")
        on, off = run(exe, home, True), run(exe, home, False)
    differ = {path: (on[path], off[path]) for path in off if on[path] != off[path]}
    if differ:
        raise RuntimeError(f"another status or type with the front door on: {differ}")
    print(f"RESULT front door: {len(on)} answers, the same status and type with it on and off", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
