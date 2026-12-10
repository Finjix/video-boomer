"""ffmpeg helpers: probing, proxies for Gemini, contact sheets and speech-energy spans."""
from __future__ import annotations

import json
import math
import re
import struct
import subprocess
from pathlib import Path

FFMPEG = "ffmpeg"
FFPROBE = "ffprobe"


def run(args: list, cwd: Path | None = None) -> None:
    """Run ffmpeg; the output's folder (last argument) is created first."""
    if isinstance(args[-1], Path):
        args[-1].parent.mkdir(parents=True, exist_ok=True)
    result = subprocess.run([str(a) for a in args], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                            errors="replace")
    if result.returncode:
        raise RuntimeError(f"{args[0]} failed ({result.returncode}): {result.stderr[-3000:]}")


def probe(path: Path) -> dict:
    out = subprocess.run([FFPROBE, "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)],
                         capture_output=True, text=True, encoding="utf-8", errors="replace")
    if out.returncode:
        raise RuntimeError(f"ffprobe failed on {path}: {out.stderr}")
    return json.loads(out.stdout)


def duration(path: Path) -> float:
    return float(probe(path)["format"]["duration"])


def has_audio(path: Path) -> bool:
    return any(s.get("codec_type") == "audio" for s in probe(path)["streams"])


def proxy(src: Path, dst: Path, height: int = 360, fps: int = 12) -> Path:
    """Small H.264 copy for Gemini (a few MB)."""
    run([FFMPEG, "-v", "error", "-y", "-i", src, "-vf", f"scale=-2:{height},fps={fps}", "-c:v", "libx264", "-crf", "32",
         "-preset", "veryfast", "-c:a", "aac", "-b:a", "64k", "-ac", "1", dst])
    return dst


def audio_proxy(src: Path, dst: Path, start: float | None = None, length: float | None = None) -> Path:
    """Small mono copy of the sound for Gemini, optionally only [start, start + length]."""
    window = (["-ss", f"{start:.3f}"] if start else []) + (["-t", f"{length:.3f}"] if length else [])
    run([FFMPEG, "-v", "error", "-y", *window, "-i", src, "-vn", "-ac", "1", "-ar", "16000", "-b:a", "48k", dst])
    return dst


def sheet(src: Path, dst: Path, fps: float = 2, columns: int = 5, width: int = 400) -> Path:
    """A contact sheet of a clip (frames every 1/fps seconds)."""
    seconds = duration(src)
    rows = max(1, math.ceil(seconds * fps / columns))
    run([FFMPEG, "-v", "error", "-y", "-i", src, "-vf", f"fps={fps},scale={width}:-2,tile={columns}x{rows}",
         "-frames:v", "1", "-q:v", "4", dst])
    return dst


def image_grid(images: list[Path], dst: Path, columns: int = 4, width: int = 480, labels: list[str] | None = None) -> Path:
    """Images side by side with labels, for reviewing keyframes at a glance."""
    from PIL import Image, ImageDraw
    thumbs = []
    for p in images:
        with Image.open(p) as im:
            im = im.convert("RGB")
            im.thumbnail((width, width * 2))
            thumbs.append(im.copy())
    if not thumbs:
        raise ValueError("no images")
    cell_w = max(t.width for t in thumbs)
    cell_h = max(t.height for t in thumbs) + 28
    rows = math.ceil(len(thumbs) / columns)
    grid = Image.new("RGB", (cell_w * columns, cell_h * rows), "black")
    draw = ImageDraw.Draw(grid)
    for i, t in enumerate(thumbs):
        x, y = (i % columns) * cell_w, (i // columns) * cell_h
        grid.paste(t, (x, y + 28))
        if labels:
            draw.text((x + 6, y + 6), labels[i], fill="white")
    dst.parent.mkdir(parents=True, exist_ok=True)
    grid.save(dst, quality=88)
    return dst


def energy(src: Path, frame: float = 0.02) -> list[float]:
    """Per-frame RMS level (dBFS) of the audio, mono 16 kHz."""
    out = subprocess.run([FFMPEG, "-v", "error", "-i", str(src), "-vn", "-ac", "1", "-ar", "16000", "-f", "s16le", "-"],
                         capture_output=True)
    if out.returncode:
        raise RuntimeError(f"could not decode audio of {src}")
    samples = struct.unpack(f"<{len(out.stdout) // 2}h", out.stdout[: len(out.stdout) // 2 * 2])
    hop = int(16000 * frame)
    levels = []
    for i in range(0, len(samples) - hop + 1, hop):
        chunk = samples[i:i + hop]
        rms = math.sqrt(sum(s * s for s in chunk) / hop) / 32768
        levels.append(20 * math.log10(max(rms, 1e-6)))
    return levels


def snap_speech(levels: list[float], start: float, end: float, frame: float = 0.02, limit: float = 0.6,
                lo_bound: float = 0.0, hi_bound: float = 1e9) -> tuple[float, float]:
    """Fine-tune a rough speech span (e.g. from Gemini) to the loud run of audio around it.

    Runs of frames above max(noise floor + 9 dB, local peak - 24 dB), with gaps up to 0.15 s bridged, that overlap the
    rough span are taken as the speech. Each edge moves at most `limit` seconds and never past the neighbouring lines
    (lo_bound / hi_bound); when the audio gives no clear answer the rough span is kept."""
    if not levels or end <= start:
        return start, end
    lo, hi = max(0, int((start - limit) / frame)), min(len(levels), int((end + limit) / frame) + 1)
    window = levels[lo:hi]
    if not window:
        return start, end
    floor = sorted(levels)[len(levels) // 10]
    threshold = max(floor + 9, max(window) - 24)
    runs, current, gap = [], None, 0
    for i, v in enumerate(window):
        if v >= threshold:
            current = [i, i] if current is None else [current[0], i]
            gap = 0
        elif current is not None:
            gap += 1
            if gap * frame > 0.15:
                runs.append(current); current, gap = None, 0
    if current is not None:
        runs.append(current)
    s0, e0 = (start / frame) - lo, (end / frame) - lo
    overlap = lambda r: min(r[1] + 1, e0) - max(r[0], s0)
    # a run that only grazes the span belongs to a neighbouring line
    hit = [r for r in runs if overlap(r) * frame >= min(0.2, 0.5 * (r[1] + 1 - r[0]) * frame)]
    if not hit:
        return start, end
    s = (lo + hit[0][0]) * frame
    e = (lo + hit[-1][1] + 1) * frame
    s = min(max(s, start - limit, lo_bound), start + limit)
    e = max(min(e, end + limit, hi_bound), end - limit)
    if e - s < 0.3:
        return start, end
    return round(s, 2), round(e, 2)


def speech_threshold(levels: list[float]) -> float:
    """Level (dBFS) above which a frame counts as voice: well over the clip's noise floor, not far under its peak."""
    if not levels:
        return 0.0
    ordered = sorted(levels)
    return max(ordered[len(ordered) // 10] + 12, ordered[-1] - 22)


def speech_bounds(levels: list[float], start: float, end: float, frame: float = 0.02,
                  gap: float = 0.35) -> tuple[float, float]:
    """Where the voice really starts and stops around a transcribed span [start, end].

    Gemini's timestamps often stop before the last syllable has died away (a held or shouted final word), so a cut made
    at its `end` clips the word. From the span, walk outwards while loud frames keep coming with silences shorter than
    `gap`; the result is never inside [start, end]."""
    if not levels:
        return start, end
    thr = speech_threshold(levels)
    loud = [v >= thr for v in levels]
    n = len(levels)
    i = min(n - 1, max(0, int(end / frame)))
    last, quiet = i, 0
    while i < n:
        if loud[i]:
            last, quiet = i, 0
        else:
            quiet += 1
            if quiet * frame > gap:
                break
        i += 1
    j = min(n - 1, max(0, int(start / frame)))
    first, quiet = j, 0
    while j >= 0:
        if loud[j]:
            first, quiet = j, 0
        else:
            quiet += 1
            if quiet * frame > gap:
                break
        j -= 1
    return round(min(start, first * frame), 2), round(max(end, (last + 1) * frame), 2)


def voiced(levels: list[float], t0: float, t1: float, frame: float = 0.02) -> bool:
    """True when the window [t0, t1] holds voice (a third of its frames above the speech threshold)."""
    a, b = max(0, int(t0 / frame)), min(len(levels), int(t1 / frame) + 1)
    if b <= a:
        return False
    thr = speech_threshold(levels)
    return sum(v >= thr for v in levels[a:b]) >= max(1, (b - a) / 3)


def find_pause(levels: list[float], start: float, end: float, expect: float, frame: float = 0.02,
               search: float = 0.6, width: float = 0.12) -> float:
    """The quietest `width`-long moment near `expect` inside a spoken span: where to split a subtitle."""
    lo = max(start + 0.2, expect - search)
    hi = min(end - 0.2, expect + search)
    if hi <= lo or not levels:
        return expect
    n = max(1, int(width / frame))
    best, best_t = None, expect
    i = int(lo / frame)
    while i * frame <= hi and i + n <= len(levels):
        level = sum(levels[i:i + n]) / n
        if best is None or level < best - 0.5 or (abs(level - best) <= 0.5 and abs(i * frame - expect) < abs(best_t - expect)):
            best, best_t = level, i * frame + width / 2
        i += 1
    return round(best_t, 2)


def snap_lines(levels: list[float], lines: list[dict]) -> list[dict]:
    """Snap every line's rough span (its "rough" field, else start/end) without crossing its neighbours."""
    lines = sorted(lines, key=lambda l: float((l.get("rough") or [l.get("start", 0)])[0]))
    rough = [tuple(float(x) for x in (l.get("rough") or [l["start"], l["end"]])) for l in lines]
    out = []
    for i, line in enumerate(lines):
        lo = rough[i - 1][1] if i else 0.0
        hi = rough[i + 1][0] if i + 1 < len(rough) else 1e9
        start, end = snap_speech(levels, *rough[i], lo_bound=lo, hi_bound=hi)
        out.append({**line, "rough": list(rough[i]), "start": start, "end": end})
    for a, b in zip(out, out[1:]):              # never overlap: meet in the middle of any remaining overlap
        if a["end"] > b["start"]:
            mid = round((a["end"] + b["start"]) / 2, 2)
            a["end"], b["start"] = mid, mid
    return out


def motion(src: Path) -> list[float]:
    """Per-frame luma difference to the previous frame (YDIF, on a small proxy); index 0 is always 0."""
    out = subprocess.run([FFMPEG, "-hide_banner", "-nostats", "-i", str(src), "-map", "0:v:0", "-vf",
                          "scale=320:-2,signalstats,metadata=print:key=lavfi.signalstats.YDIF:file=-", "-an", "-f", "null", "-"],
                         capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
    return [float(v) for v in re.findall(r"YDIF=([0-9.]+)", out)]


def moving_range(src: Path, fps: float | None = None) -> tuple[float, float]:
    """(first, last) seconds of real motion: generators often open on a held keyframe and end on ~0.2 s of
    near-still frames, which read as a stutter right before a cut."""
    diffs = motion(src)
    if len(diffs) < 4:
        return 0.0, duration(src)
    if fps is None:
        rate = next(s for s in probe(src)["streams"] if s["codec_type"] == "video")["r_frame_rate"]
        num, den = (float(x) for x in rate.split("/"))
        fps = num / den
    body = sorted(diffs[1:])
    still = max(0.6, 0.15 * body[len(body) // 2])
    moving = [i for i, d in enumerate(diffs) if i > 0 and d >= still]
    if not moving:
        return 0.0, len(diffs) / fps
    first = max(0, moving[0] - 1) / fps          # the frame before the first change is where motion starts
    last = (moving[-1] + 1) / fps                # include the last frame that still changed
    return round(first, 3), round(last, 3)


def corner_motion(src: Path, start: float | None = None, length: float | None = None) -> float:
    """Mean frame-to-frame luma change in the busier of the two top corners (a third of the width, 30% of the height).

    A snowy background whose snow is frozen scores ~1.5-3; real falling snow or a moving camera scores 4+.
    Magi's repeated 25th frames (diff 0) are left out."""
    best = 0.0
    for x in ("0", "iw*2/3"):
        window = (["-ss", f"{start:.3f}"] if start is not None else []) + (["-t", f"{length:.3f}"] if length else [])
        out = subprocess.run([FFMPEG, "-hide_banner", "-nostats", *window, "-i", str(src), "-map", "0:v:0", "-vf",
                              f"crop=iw/3:ih*0.3:{x}:0,scale=320:-2,signalstats,"
                              "metadata=print:key=lavfi.signalstats.YDIF:file=-", "-an", "-f", "null", "-"],
                             capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
        values = [float(v) for v in re.findall(r"YDIF=([0-9.]+)", out)[1:]]
        values = [v for v in values if v > 0.05]
        if values:
            best = max(best, sum(values) / len(values))
    return round(best, 2)


def snow_layer(dst: Path, size: tuple[int, int] = (1920, 1080), seconds: float = 8.0, fps: int = 24, seed: int = 7) -> Path:
    """A seamlessly looping falling-snow matte (white flakes on black, grey = opacity) for compositing over shots.

    Three depths: many small far flakes, mid flakes, and a few big soft flakes rushing past the lens; all drift
    diagonally with the wind and sway a little. Every flake travels a whole number of frame heights per loop, so the
    last frame meets the first."""
    import random
    from PIL import Image, ImageDraw, ImageFilter
    if dst.exists():
        return dst
    w, h = size
    rnd = random.Random(seed)
    n_frames = int(seconds * fps)
    layers = [  # count, radius range, loops per clip (speed), opacity, blur, wind (x per y)
        (420, (0.9, 1.7), (2, 3), 150, 0.0, 0.35),
        (160, (2.0, 3.6), (3, 5), 200, 0.8, 0.45),
        (14, (8.0, 15.0), (6, 8), 120, 5.0, 0.55),
    ]
    flakes = []
    for count, (r0, r1), (l0, l1), alpha, blur, wind in layers:
        flakes.append([(rnd.uniform(0, w), rnd.uniform(0, h), rnd.uniform(r0, r1), rnd.randint(l0, l1),
                        rnd.uniform(0, 6.283), rnd.uniform(8, 30)) for _ in range(count)] + [(alpha, blur, wind)])
    dst.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.Popen([FFMPEG, "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "gray", "-s", f"{w}x{h}",
                             "-r", str(fps), "-i", "-", "-c:v", "libx264", "-crf", "16", "-pix_fmt", "yuv420p",
                             str(dst)], stdin=subprocess.PIPE)
    for k in range(n_frames):
        phase = k / n_frames
        frame = Image.new("L", (w, h), 0)
        for layer in flakes:
            alpha, blur, wind = layer[-1]
            img = Image.new("L", (w, h), 0)
            draw = ImageDraw.Draw(img)
            for x0, y0, r, loops, sway, amp in layer[:-1]:
                travel = loops * (h + 40) * phase
                y = (y0 + travel) % (h + 40) - 20
                x = (x0 + wind * travel + amp * math.sin(sway + 6.283 * loops * phase)) % (w + 40) - 20
                draw.ellipse([x - r, y - r, x + r, y + r], fill=alpha)
            if blur:
                img = img.filter(ImageFilter.GaussianBlur(blur))
            frame = _lighter(frame, img)
        proc.stdin.write(frame.tobytes())
    proc.stdin.close()
    if proc.wait():
        raise RuntimeError("snow layer encode failed")
    return dst


def _lighter(a, b):
    from PIL import ImageChops
    return ImageChops.lighter(a, b)
