#!/usr/bin/env python3
"""Make a fake recording to try the transcript and the pictures on (#511).

The hub never runs this. It writes what the recorder makes: a WebM with VP9 and
Opus, 1920x1080 at 15 pictures a second, without a length or an index; the tab's
sound on the left, the microphone on the right. Everything in it is invented:
generated voices, drawn slides, and a corner that moves all the time like a
webcam. The microphone also hears the tab, quieter and a little later, as it
does from loudspeakers.

    python3 tools/make_test_capture.py out.webm --voices DIR [--minutes 2] [--mic on|off|none]

``--mic off``: a silent right channel; ``none``: one channel only.
Beside the video it writes ``out.truth.json``: what was said when and by whom,
and when each slide came up. It needs PyAV, Pillow, numpy and piper-tts, and two
piper voices in DIR (``python3 -m piper.download_voices en_US-lessac-medium
en_GB-alan-medium``). Do not commit what it makes.
"""
import argparse
import fractions
import json
import random
import sys
from pathlib import Path

import av
import numpy as np
from PIL import Image, ImageDraw, ImageFont

RATE = 48000
FPS = 15
W, H = 1920, 1080
CAM = (1536, 810, 352, 240)             # the webcam corner: x, y, width, height
ECHO_GAIN, ECHO_LATE = 0.22, 0.09

THINGS = ("greenhouse", "bird table", "garden shed", "rain barrel", "compost heap", "stone path", "vegetable bed",
          "wooden bench", "small pond", "apple tree", "climbing rose", "herb corner")
PARTS = ("the roof", "the foundation", "the paint", "the delivery", "the drainage", "the lighting", "the budget",
         "the measurements", "the tools", "the watering plan")
DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday")
OTHERS = ("Let us look at the {t} now. The main question is {p}, and we need an answer before {d}.",
          "For the {t}, I would like to keep {p} simple. We can always improve it in the spring.",
          "The drawing shows the {t} from the south side. You can see {p} marked in green.",
          "We measured the {t} twice last week. The numbers for {p} were almost the same both times.",
          "If it rains on {d}, the work on the {t} moves by one day, and {p} has to wait as well.")
ME = ("I agree about the {t}. I can take care of {p} on {d}.",
      "My only worry with the {t} is {p}. Could we ask for a second opinion?",
      "Good. I will write down that {p} of the {t} is finished by {d}.",
      "That works for me. I will order the material for the {t} this afternoon.")
SHORT = ("Yes, exactly.", "Right, that makes sense.", "Okay, thank you.")


def script(minutes: float, rng: random.Random):
    """Turns as (side, text), more than enough for the time."""
    out = []
    while len(out) < minutes * 14 + 8:
        fill = lambda s: s.format(t=rng.choice(THINGS), p=rng.choice(PARTS), d=rng.choice(DAYS))  # noqa: E731
        out.append(("others", fill(rng.choice(OTHERS))))
        if rng.random() < .3:
            out.append(("others", fill(rng.choice(OTHERS))))
        out.append(("me", fill(rng.choice(ME)) if rng.random() < .75 else rng.choice(SHORT)))
    return out


def speak(voices: Path, name: str):
    try:
        from piper_tts import PiperVoice
    except ImportError:                 # before 2.0
        from piper import PiperVoice
    v = PiperVoice.load(str(voices / f"{name}.onnx"))

    def say(text: str) -> np.ndarray:
        x = np.concatenate([c.audio_float_array for c in v.synthesize(text)])
        n = int(len(x) * RATE / v.config.sample_rate)
        return np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x).astype(np.float32) * .6
    return say


def sound(minutes: float, voices: Path, rng: random.Random):
    n = int(minutes * 60 * RATE)
    left, right = np.zeros(n, np.float32), np.zeros(n, np.float32)
    say = {"others": speak(voices, "en_US-lessac-medium"), "me": speak(voices, "en_GB-alan-medium")}
    truth, at = [], int(1.5 * RATE)
    for side, text in script(minutes, rng):
        x = say[side](text)
        if at + len(x) + RATE > n:
            break
        (left if side == "others" else right)[at:at + len(x)] += x
        truth.append({"start": round(at / RATE, 2), "end": round((at + len(x)) / RATE, 2), "who": side, "text": text})
        # Mostly a pause; sometimes the next one starts a little early.
        at += len(x) + int(RATE * (rng.uniform(.3, 1.4) if rng.random() < .85 else -.4))
    late = int(ECHO_LATE * RATE)
    heard = np.convolve(left, np.ones(9, np.float32) / 9, "same")   # a loudspeaker and a room, duller
    right[late:] += ECHO_GAIN * heard[:-late]
    noise = np.random.default_rng(1)
    right += noise.normal(0, .0015, n).astype(np.float32)
    return left, right, truth


def slide(i: int, rng: random.Random) -> Image.Image:
    """Slides share one template, as real ones do: many differ in their words only."""
    im = Image.new("RGB", (W, H), "#ffffff")
    d = ImageDraw.Draw(im)
    font = lambda s: ImageFont.load_default(s)      # noqa: E731
    d.rectangle((0, 0, W, 20), fill="#2f6f4f")
    thing = THINGS[i % len(THINGS)]
    d.text((110, 90), f"{i + 1}. The {thing}", font=font(76), fill="#1d2b24")
    if i % 4 == 3:
        for k in range(7):
            h = rng.randint(80, 520)
            d.rectangle((160 + k * 180, 860 - h, 280 + k * 180, 860), fill=("#2f6f4f", "#c98a2b")[k % 2])
            d.text((180 + k * 180, 880), DAYS[k % 6][:3], font=font(34), fill="#1d2b24")
    else:
        for k in range(4):
            d.text((150, 270 + k * 120), f"-  {rng.choice(PARTS).capitalize()} for the {rng.choice(THINGS)}, "
                                         f"{rng.choice(DAYS)}", font=font(46), fill="#33413a")
    d.text((110, 1010), "Garden plan (invented)", font=font(28), fill="#7a857f")
    return im


def webcam(k: int) -> Image.Image:
    """One moment of somebody moving in front of a camera, with its noise."""
    _, _, w, h = CAM
    a = k / 45 * 2 * np.pi
    im = Image.new("RGB", (w, h), "#6d7f92")
    d = ImageDraw.Draw(im)
    x, y = w / 2 + 38 * np.sin(a) + 9 * np.sin(5 * a), h / 2 - 8 + 11 * np.sin(2 * a)
    d.rectangle((20, 14, 90, 110), fill="#8d6a4a")
    d.ellipse((x - 95, y + 48, x + 95, y + 230), fill="#38506e")
    d.ellipse((x - 42, y - 56, x + 42, y + 56), fill="#d9ab8a")
    m = 6 + 6 * abs(np.sin(7 * a))
    d.ellipse((x - 15, y + 24 - m / 2, x + 15, y + 24 + m / 2), fill="#7a2f2f")
    noise = np.random.default_rng(k).normal(0, 5, (h, w, 1))
    return Image.fromarray(np.clip(np.asarray(im) + noise, 0, 255).astype(np.uint8))


def planes(im: Image.Image):
    f = av.VideoFrame.from_image(im).reformat(format="yuv420p")
    return [np.frombuffer(p, np.uint8).reshape(-1, p.line_size)[:, :p.width].copy() for p in f.planes]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("out", type=Path)
    ap.add_argument("--voices", type=Path, required=True)
    ap.add_argument("--minutes", type=float, default=2)
    ap.add_argument("--mic", choices=("on", "off", "none"), default="on")
    ap.add_argument("--seed", type=int, default=7)
    a = ap.parse_args()
    rng = random.Random(a.seed)
    left, right, truth = sound(a.minutes, a.voices, rng)
    if a.mic != "on":
        right[:] = 0
        truth = [t for t in truth if t["who"] == "others"]
    total = int(a.minutes * 60 * FPS)
    slides, at = [], 0.0
    while at < a.minutes * 60 - 5:
        slides.append(round(at, 2))
        at += rng.uniform(9, 22) if a.minutes <= 5 else rng.uniform(20, 160)

    box = av.open(str(a.out), "w", format="webm", options={"live": "1"})    # no length, no index: as MediaRecorder
    v = box.add_stream("libvpx-vp9", rate=FPS, options={"deadline": "realtime", "cpu-used": "8", "row-mt": "1",
                                                        "tile-columns": "3", "lag-in-frames": "0"})
    c = v.codec_context
    c.width, c.height, c.pix_fmt, c.bit_rate, c.gop_size, c.thread_count = W, H, "yuv420p", 1_500_000, 100, 8
    s = box.add_stream("libopus", rate=RATE, layout="mono" if a.mic == "none" else "stereo")
    s.codec_context.bit_rate = 128_000
    cams = [planes(webcam(k)) for k in range(45)]
    x, y, _, _ = CAM
    cur, step, sent = None, RATE // FPS, 0
    for n in range(total):
        i = sum(t <= n / FPS for t in slides) - 1
        if cur is None or cur[0] != i:
            cur = (i, planes(slide(i, rng)))
        f = av.VideoFrame(W, H, "yuv420p")
        for k, (p, base, cam) in enumerate(zip(f.planes, cur[1], cams[n % 45])):
            b, c = base.copy(), 1 if k == 0 else 2
            b[y // c:y // c + cam.shape[0], x // c:x // c + cam.shape[1]] = cam
            full = np.zeros((p.height, p.line_size), np.uint8)
            full[:, :b.shape[1]] = b
            p.update(full.tobytes())
        f.pts, f.time_base = n, fractions.Fraction(1, FPS)
        box.mux(v.encode(f))
        chans = [left[sent:sent + step]] if a.mic == "none" else [left[sent:sent + step], right[sent:sent + step]]
        pcm = (np.clip(np.stack(chans, 1), -1, 1) * 32767).astype(np.int16)
        g = av.AudioFrame.from_ndarray(pcm.reshape(1, -1), "s16", "mono" if a.mic == "none" else "stereo")
        g.sample_rate, g.pts, g.time_base = RATE, sent, fractions.Fraction(1, RATE)
        sent += step
        box.mux(s.encode(g))
    box.mux(v.encode(None))
    box.mux(s.encode(None))
    box.close()
    a.out.with_suffix(".truth.json").write_text(json.dumps(
        {"seconds": a.minutes * 60, "slides": slides, "said": truth}, indent=1), encoding="utf-8")
    print(f"{a.out}: {a.out.stat().st_size / 1e6:.1f} MB, {len(slides)} slides, {len(truth)} turns")
    return 0


if __name__ == "__main__":
    sys.exit(main())
