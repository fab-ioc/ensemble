"""Reads one video capture: its transcript and its pictures (#511, experimental).

The hub starts it (``capture_jobs.py``), at low priority, with the Python of the
optional environment ``capture_tools.py`` makes. **Nothing in Ensemble imports
it**, and it imports nothing of Ensemble: faster-whisper, PyAV and Pillow (and
the numpy they bring) live only there. One run reads one capture and ends.

::

    python -I capture_worker.py <capture folder> <video name> <model folder> <threads>

It writes in the capture's folder, and nowhere else:

* ``transcript-work/``: what is done so far. A run that is stopped (the hub
  restarts) is gone on with from there; it goes when the run is complete.
* ``pictures/``: ``0001-00-01-23.jpg`` ... and ``pictures.json``.
* ``transcript.txt`` for reading, and ``transcript.json``: written last, so it
  is there only when everything is.

It says how far it is on stdout, one JSON object a line, and ends when its stdin
closes: a hub that is gone leaves none behind. No word of a transcript goes to
stdout or stderr, which the hub keeps in a log.
"""
import difflib
import itertools
import json
import os
import shutil
import sys
import threading
import time
import traceback
from pathlib import Path

RATE = 16000                    # what the speech model takes
PART_S = 300                    # sound is read in parts of about this length: memory stays the same for any length
SIDES = ("others", "me")        # the tab is the left channel, the microphone the right

# Pictures: one look a second, at 160x90, in cells of 5x5 of those pixels.
SMALL = (160, 90)
CELL = 5
MOVES = 6                       # a cell moved: a pixel of it differs this much from one second before
DIFFERS = 22                    # a cell shows something else: it differs this much from the picture taken
BUSY_S, BUSY = 30, .25          # it moves in a quarter of the seconds around it: a webcam, a film. Not looked at.
CHANGED = .02                   # so much of the rest shows something else: another slide


class Failed(Exception):
    def __init__(self, code, reason):
        super().__init__(reason)
        self.code, self.reason = code, reason


def tell(**what):
    sys.stdout.write(json.dumps(what) + "\n")
    sys.stdout.flush()


def write(path: Path, text: str):
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def clock(s: float) -> str:
    s = int(s)
    return f"{s // 3600:02d}:{s // 60 % 60:02d}:{s % 60:02d}"


# ---------------------------------------------------------------------------
# Pictures
# ---------------------------------------------------------------------------

def looks(video: Path, threads: int, length: float):
    """One small grey picture a second, their times, and the times of the video's key pictures."""
    import av
    import numpy as np
    small, times, keys, due, told = [], [], [], None, 0.0
    with av.open(str(video)) as box:
        if not box.streams.video:
            return np.zeros((0, SMALL[1], SMALL[0]), np.uint8), [], []
        v = box.streams.video[0]
        v.codec_context.thread_type, v.codec_context.thread_count = "AUTO", threads
        for f in box.decode(v):
            if f.time is None:
                continue
            if f.key_frame:
                keys.append(f.time)
            if due is not None and f.time < due:
                continue
            due = f.time + .999
            g = f.reformat(width=SMALL[0], height=SMALL[1], format="gray", interpolation="AREA").planes[0]
            small.append(np.frombuffer(g, np.uint8).reshape(SMALL[1], -1)[:, :SMALL[0]].copy())
            times.append(f.time)
            if time.monotonic() - told > 2:
                told = time.monotonic()
                tell(step="pictures", at=min(.9, .9 * f.time / length) if length else 0)
    return np.stack(small) if small else np.zeros((0, SMALL[1], SMALL[0]), np.uint8), times, keys


def cells(a, b):
    """How much each cell of two small pictures differs: its most different pixel."""
    import numpy as np
    d = np.abs(a.astype(np.int16) - b.astype(np.int16))
    h, w = SMALL[1] // CELL, SMALL[0] // CELL
    return d.reshape(h, CELL, w, CELL).max((1, 3))


def slides(small):
    """What was shown: ``[(from, look, [again, ...])]`` as positions in ``small``.

    A webcam moves nearly always, a slide only when it changes. So a cell that
    moves in many of the seconds *around* a moment is left out at that moment
    (before and after: the whole recording is here), with the cells beside it."""
    import numpy as np
    n = len(small)
    if not n:
        return []
    moved = np.zeros((n, SMALL[1] // CELL, SMALL[0] // CELL), bool)
    for t in range(1, n):
        moved[t] = cells(small[t], small[t - 1]) > MOVES
    total = np.concatenate([np.zeros((1, *moved.shape[1:]), np.int32), np.cumsum(moved, 0, np.int32)])
    busy = np.empty_like(moved)
    for t in range(n):
        a, b = max(0, t - BUSY_S), min(n, t + BUSY_S + 1)
        m = total[b] - total[a] > max(3, BUSY * (b - a))
        p = np.pad(m, 1)
        busy[t] = np.any([p[1 + y:p.shape[0] - 1 + y, 1 + x:p.shape[1] - 1 + x]
                          for y in (-1, 0, 1) for x in (-1, 0, 1)], 0)

    def other(a, b):
        look = ~busy[a] & ~busy[b]
        if look.mean() < .15:           # hardly anything but moving pictures: nothing to tell slides by
            return False
        return (cells(small[a], small[b]) > DIFFERS)[look].mean() >= CHANGED

    def settled(t):
        return t + 1 >= n or (moved[t + 1] & ~busy[t]).mean() < CHANGED / 2

    spans, start = [], 0
    for t in range(1, n):
        if settled(t) and other(start, t):
            spans.append((start, t - 1))
            start = t
    spans.append((start, n - 1))
    out = []
    for a, b in spans:
        # The last quiet look: what was added in small steps is on it.
        look = next((t for t in range(b, a, -1) if settled(t) and settled(t - 1) and not other(a, t)), a)
        same = next((s for s in out if not other(s[1], look)), None)
        if same:
            same[2].append(a)
        else:
            out.append((a, look, []))
    return out


def pictures(video: Path, work: Path, threads: int, length: float) -> bool:
    """False: an earlier run made them."""
    done, new = work / "pictures", work / "pictures-new"
    if done.is_dir():
        return False
    import av
    small, times, keys = looks(video, threads, length)
    found = slides(small)
    del small
    shutil.rmtree(new, ignore_errors=True)
    new.mkdir()
    want = sorted((times[look], k) for k, (_, look, _) in enumerate(found))
    names = [f"{k + 1:04d}-{clock(times[a]).replace(':', '-')}.jpg" for k, (a, _, _) in enumerate(found)]
    if want:
        # The recorder's file has no index, so it is read again from the front;
        # only the stretches that hold a wanted picture are decoded.
        need = {max((s for s in keys if s <= t), default=0) for t, _ in want}
        with av.open(str(video)) as box:
            v = box.streams.video[0]
            v.codec_context.thread_type, v.codec_context.thread_count = "SLICE", threads
            on = False
            for p in box.demux(v):
                if p.is_keyframe and p.pts is not None:
                    on = float(p.pts * p.time_base) in need
                if not on:
                    continue
                for f in p.decode():
                    while want and f.time is not None and f.time >= want[0][0]:
                        f.to_image().save(new / names[want.pop(0)[1]], quality=88, optimize=True)
                if not want:
                    break
    if want:
        raise Failed("bad_video", "The pictures could not be taken from the video.")
    write(new / "pictures.json", json.dumps({"version": 1, "pictures": [
        {"file": names[k], "time": round(times[a], 1), "again": [round(times[x], 1) for x in again]}
        for k, (a, _, again) in enumerate(found)]}, indent=1))
    os.rename(new, done)
    return True


# ---------------------------------------------------------------------------
# Speech
# ---------------------------------------------------------------------------

def sound(video: Path, work: Path) -> dict:
    """Each side's sound as the model takes it, in a file: an hour is 115 MB a
    side, which is read part by part and never held whole."""
    import av
    import numpy as np
    info = work / "sound.json"
    if info.is_file():
        return json.loads(info.read_text(encoding="utf-8"))
    at, sides, peak, apart = 0, 0, [0, 0], 0
    with av.open(str(video)) as box:
        if box.streams.audio:
            a = box.streams.audio[0]
            sides = min(2, a.codec_context.channels)
            to = av.AudioResampler("s16", "stereo" if sides == 2 else "mono", RATE)
            outs = [open(work / f"{s}.pcm", "wb") for s in SIDES[:sides]]
            try:
                for f in box.decode(a):
                    begins = None if f.time is None else int(f.time * RATE)
                    if begins is not None and begins - at > RATE // 5:      # nothing was recorded for a while
                        for o in outs:
                            o.write(bytes(2 * (begins - at)))
                        at = begins
                    for r in to.resample(f):
                        x = r.to_ndarray().reshape(-1, sides)
                        for k, o in enumerate(outs):
                            o.write(x[:, k].tobytes())
                            peak[k] = max(peak[k], int(np.abs(x[:, k].astype(np.int32)).max(initial=0)))
                        if sides == 2 and len(x):
                            apart = max(apart, int(np.abs(x[:, 0].astype(np.int32) - x[:, 1]).max()))
                        at += len(x)
            finally:
                for o in outs:
                    o.close()
    # No microphone: one channel, a silent one, or the tab's sound on both.
    heard = [s for k, s in enumerate(SIDES[:sides]) if peak[k] > 60]
    if sides == 2 and apart <= 60 and "others" in heard:
        heard = ["others"]
    got = {"samples": at, "sides": heard}
    write(info, json.dumps(got))
    return got


def parts(work: Path, got: dict):
    """Where to cut: about every ``PART_S``, at the quietest moment nearby."""
    import numpy as np
    n, cuts = got["samples"], [0]
    tracks = [np.memmap(work / f"{s}.pcm", np.int16, "r") for s in got["sides"]]
    step = RATE // 5
    while tracks and n - cuts[-1] > PART_S * RATE * 1.3:
        a = cuts[-1] + int(PART_S * RATE * .85)
        loud = np.zeros(int(PART_S * .3 * RATE) // step)
        for t in tracks:
            x = np.asarray(t[a:a + len(loud) * step], np.float32).reshape(-1, step)
            loud += np.abs(x).mean(1)
        # Quiet for a while, not only between two words.
        loud = np.convolve(loud, np.ones(3), "same")
        cuts.append(a + int(loud[1:-1].argmin() + 1) * step + step // 2)
    return list(zip(cuts, cuts[1:] + [n]))


def speech(work: Path, model_dir: Path, threads: int) -> list:
    """Every word: ``[side, start, end, word]``. Each part is written down when it is done."""
    import numpy as np
    got = sound(work.parent / VIDEO[0], work)
    todo = [(a, b, s) for a, b in parts(work, got) for s in got["sides"] if b > a]
    path = work / "words.json"
    have = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {"done": 0, "words": [], "language": ""}
    if have["done"] < len(todo):
        from faster_whisper import WhisperModel
        from faster_whisper.vad import get_speech_timestamps
        model = WhisperModel(str(model_dir), device="cpu", compute_type="int8", cpu_threads=threads, num_workers=1)
        for k in range(have["done"], len(todo)):
            a, b, side = todo[k]
            tell(step="transcript", at=k / len(todo))
            x = np.fromfile(work / f"{side}.pcm", np.int16, b - a, offset=2 * a).astype(np.float32) / 32768
            if get_speech_timestamps(x):
                def hear(language):
                    return model.transcribe(x, language=language, beam_size=5, vad_filter=True, word_timestamps=True,
                                            condition_on_previous_text=False)
                segs, info = hear(None)
                if info.language_probability < .7 and have["language"]:
                    segs, info = hear(have["language"])     # too little said to tell the language by
                for s in segs:
                    have["words"] += [[side, round(a / RATE + w.start, 2), round(a / RATE + w.end, 2), w.word]
                                      for w in s.words or []]
                    tell(step="transcript", at=(k + min(1, s.end * RATE / (b - a))) / len(todo))
                have["language"] = have["language"] or info.language
            have["done"] = k + 1
            write(path, json.dumps(have, ensure_ascii=False))
            tell(step="transcript", at=(k + 1) / len(todo), saved=True)
    return have


def plain(word: str) -> str:
    return "".join(c for c in word.casefold() if c.isalnum())


def lines_of(words: list) -> list:
    """One side's words as lines: a new one after a silence, or at a sentence's end once it is long."""
    out = []
    for w in words:
        _, a, b, text = w
        if out and a - out[-1][-1][2] <= 1 and not (out[-1][-1][3].rstrip()[-1:] in ".?!…。？！"
                                                    and b - out[-1][0][1] > 8):
            out[-1].append(w)
        else:
            out.append([w])
    return out


def once(others: list, me: list) -> list:
    """My lines without what the microphone only heard from the loudspeakers.

    Those words are in the others' at the same time. Three or more in a row are an
    echo; three to five that come clearly later only near another echo, for both can
    say "Thank you very much". Fewer are one only near an echo and hardly later than
    theirs: both can say "Okay" at once. An odd word or two left beside an echo was misheard if
    the others were speaking just then; else it is mine, like a short answer
    right after their question."""
    lines = lines_of(me)
    found = []                          # per line: (from, how many, how much later than theirs)
    for line in lines:
        a, b = line[0][1] - 1, line[-1][2] + 1
        near = [w for w in others if w[2] > a and w[1] < b]
        blocks = difflib.SequenceMatcher(None, [plain(w[3]) for w in line], [plain(w[3]) for w in near],
                                         autojunk=False).get_matching_blocks()
        # The middle one of the differences: one word's time can be far off.
        found.append([(m.a, m.size, sorted(abs(line[m.a + k][1] - near[m.b + k][1])
                                           for k in range(m.size))[m.size // 2]) for m in blocks if m.size])
    echoes = [line[a][1] for line, got in zip(lines, found) for a, n, late in got
              if n >= 6 and late < 1 or n >= 3 and late < .3]

    def over(w):                        # said while the others spoke
        t = (w[1] + w[2]) / 2
        return any(o[1] - .15 <= t <= o[2] + .15 for o in others)

    out = []
    for line, got in zip(lines, found):
        heard = any(abs(line[0][1] - t) < 60 for t in echoes)
        gone = set()
        for a, n, late in got:
            if (n >= 6 or n >= 3 and (heard or late < .3)) and late < 1 or heard and late < .3 and n * 2 > len(line):
                gone.update(range(a, a + n))
        for echo, g in itertools.groupby(range(len(line)), gone.__contains__):
            left = [line[k] for k in g]
            if echo or gone and len(gone) * 2 >= len(line) and len(left) < 4 and all(map(over, left)):
                continue
            out += lines_of(left)
    return out


def transcript(have: dict) -> list:
    others = [w for w in have["words"] if w[0] == "others"]
    me = [w for w in have["words"] if w[0] == "me"]
    lines = [{"start": g[0][1], "end": g[-1][2], "who": g[0][0], "text": "".join(w[3] for w in g).strip()}
             for g in lines_of(others) + once(others, me)]
    return sorted((x for x in lines if plain(x["text"])), key=lambda x: (x["start"], x["end"]))


# ---------------------------------------------------------------------------

VIDEO = [""]


def run(folder: Path, video: str, model_dir: Path, threads: int):
    import av
    VIDEO[0] = video
    work = folder / "transcript-work"
    work.mkdir(exist_ok=True)
    try:
        with av.open(str(folder / video)) as box:
            length = float(box.duration or 0) / 1e6
            if not length:
                try:
                    length = float(json.loads((folder / "meta.json").read_text(encoding="utf-8")).get("length") or 0)
                except (OSError, ValueError, TypeError):
                    length = 0.0
        tell(step="pictures", at=0)
        # "saved" only for something new: the hub counts the starts without it.
        tell(step="transcript", at=0, saved=pictures(folder / video, work, threads, length))
        have = speech(work, model_dir, threads)
    except av.FFmpegError as e:
        if isinstance(e, OSError) and e.errno == 28:
            raise
        raise Failed("bad_video", "The video could not be read: it is damaged, or not a recording.")
    lines = transcript(have)
    shutil.rmtree(folder / "pictures", ignore_errors=True)
    if (work / "pictures").is_dir():
        # A copy, then the rename below: a stop in between leaves the work to do this again from.
        shutil.rmtree(work / "pictures-out", ignore_errors=True)
        shutil.copytree(work / "pictures", work / "pictures-out")
        os.rename(work / "pictures-out", folder / "pictures")
    who = {"others": "Others", "me": "Me"}
    write(folder / "transcript.txt", "".join(f"[{clock(x['start'])}] {who[x['who']]}: {x['text']}\n" for x in lines)
          or "Nothing was said in this recording.\n")
    write(folder / "transcript.json", json.dumps(
        {"version": 1, "language": have["language"], "made": time.time(), "lines": lines}, ensure_ascii=False, indent=1))
    shutil.rmtree(work, ignore_errors=True)
    tell(done=True)


def _watch_hub():
    try:
        while os.read(0, 4096):
            pass
    except OSError:
        pass
    os._exit(0)


def main(argv) -> int:
    folder, video, model_dir, threads = Path(argv[0]), argv[1], Path(argv[2]), int(argv[3])
    if hasattr(os, "nice"):
        os.nice(19)
        try:                            # Ctrl+C in the hub's terminal is for the hub alone
            os.setpgrp()
        except OSError:
            pass
    try:                                # Linux: out of memory, this goes and not the hub
        Path("/proc/self/oom_score_adj").write_text("1000")
    except OSError:
        pass
    if os.name == "nt":                 # a thread that waits for stdin may hold up the loading of libraries there
        import av, faster_whisper, numpy, PIL.Image     # noqa: E401, F401
    threading.Thread(target=_watch_hub, daemon=True).start()
    try:
        run(folder, video, model_dir, threads)
        return 0
    except Failed as e:
        tell(failed=e.code, reason=e.reason)
    except MemoryError:
        tell(failed="no_memory", reason="There was not enough memory to read this recording.")
    except OSError as e:
        if e.errno == 28:
            tell(failed="disk_full", reason="The disk is full. Free some space, then try again.")
        else:
            raise
    return 1


if __name__ == "__main__":
    code = 1
    try:
        code = main(sys.argv[1:])
    except Exception:
        traceback.print_exc()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)              # the thread above still reads
