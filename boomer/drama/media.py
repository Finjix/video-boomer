"""Local media tools for contact sheets, listening copies, audio levels and motion."""
from __future__ import annotations

import json
import math
import re
import struct
import subprocess
import tempfile
import wave
from pathlib import Path

FFMPEG = "ffmpeg"
FFPROBE = "ffprobe"
AUDIO_RATE = 24000          # PCM samples per second, exactly 960 samples per 25 fps frame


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


def audio_proxy(src: Path, dst: Path, *, info: dict | None = None) -> Path | None:
    """Decode the first soundtrack once, with its original timing. No track is distinct from a quiet track."""
    if not any(s["codec_type"] == "audio" for s in (info or probe(src))["streams"]):
        dst.unlink(missing_ok=True)
        return None
    run([FFMPEG, "-v", "error", "-y", "-i", src, "-map", "0:a:0", "-ac", "1",
         "-af", f"aresample={AUDIO_RATE}:first_pts=0", "-c:a", "pcm_s16le", dst])
    return dst


def audio_slices(audio: Path, spans: list[tuple[Path, float, float]]) -> None:
    """Slice a decoded WAV at exact timeline boundaries. Adjacent shots share no samples."""
    with wave.open(str(audio), "rb") as source:
        rate = source.getframerate()
        for dst, start, end in spans:
            a, b = round(start * rate), round(end * rate)
            source.setpos(min(a, source.getnframes()))
            with wave.open(str(dst), "wb") as out:
                out.setparams(source.getparams())
                out.writeframes(source.readframes(b - a))


def _frames(src: Path, folder: Path, fps: float, width: int) -> list[Path]:
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.glob("f_*.jpg"):
        old.unlink()
    # Keep frame zero (the cover on a final cut), then the first frame at each labelled time.
    run([FFMPEG, "-v", "error", "-y", "-i", src, "-map", "0:v:0", "-vf",
         f"setpts=PTS-STARTPTS,select=gte(t+0.00001\\,selected_n/{fps}),scale={width}:-2",
         "-fps_mode", "passthrough", "-q:v", "3", folder / "f_%04d.jpg"])
    return sorted(folder.glob("f_*.jpg"))


def frame_sheets(src: Path, folder: Path, prefix: Path, width: int = 480, shot_at=None) -> list[Path]:
    """Six seconds per sheet. Absolute times are shared with the listening copy."""
    frames = _frames(src, folder, 2, width)
    for old in prefix.parent.glob(f"{prefix.name}_*.jpg"):
        old.unlink()
    sheets = []
    for n in range(0, len(frames), 12):
        batch = frames[n:n + 12]
        times = [k / 2 for k in range(n, n + len(batch))]
        labels = [f"{t:.1f}s" + (f" {shot_at(t)}" if shot_at else "") for t in times]
        dst = prefix.with_name(f"{prefix.name}_{n // 12 + 1:02d}.jpg")
        sheets.append(image_grid(batch, dst, width=width, labels=labels))
    return sheets


def sheet(src: Path, dst: Path, fps: float = 2, columns: int = 5, width: int = 400) -> Path:
    """One time-labelled sheet for a short source clip."""
    with tempfile.TemporaryDirectory(dir=dst.parent) as folder:
        frames = _frames(src, Path(folder), fps, width)
        return image_grid(frames, dst, columns, width, [f"{i / fps:.1f}s" for i in range(len(frames))])


def image_grid(images: list[Path], dst: Path, columns: int = 4, width: int = 480, labels: list[str] | None = None) -> Path:
    """Images side by side with labels, for reviewing keyframes at a glance."""
    from PIL import Image, ImageDraw, ImageFont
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
    columns = min(columns, len(thumbs))
    rows = math.ceil(len(thumbs) / columns)
    grid = Image.new("RGB", (cell_w * columns, cell_h * rows), "black")
    draw = ImageDraw.Draw(grid)
    try:
        font = ImageFont.truetype("arial.ttf", 20)
    except OSError:
        font = ImageFont.load_default()
    for i, t in enumerate(thumbs):
        x, y = (i % columns) * cell_w, (i // columns) * cell_h
        grid.paste(t, (x, y + 28))
        if labels:
            draw.text((x + 6, y + 6), labels[i], fill="white", font=font)
    dst.parent.mkdir(parents=True, exist_ok=True)
    grid.save(dst, quality=88)
    return dst


def energy(src: Path, frame: float = 0.02) -> list[float]:
    """RMS in dBFS per 20 ms. Reuse the clip's PCM listening copy when available."""
    if src.suffix.lower() == ".wav":
        with wave.open(str(src), "rb") as wav:
            if wav.getsampwidth() == 2 and wav.getnchannels() == 1:
                return _levels(wav.readframes(wav.getnframes()), int(wav.getframerate() * frame))
    result = subprocess.run([FFMPEG, "-v", "error", "-i", str(src), "-map", "0:a:0", "-ac", "1",
                             "-af", f"aresample={AUDIO_RATE}:first_pts=0", "-f", "s16le", "-"], capture_output=True)
    if result.returncode:
        raise RuntimeError(f"could not decode audio of {src}: {result.stderr.decode(errors='replace')}")
    return _levels(result.stdout, int(AUDIO_RATE * frame))


def _levels(pcm: bytes, hop: int) -> list[float]:
    frames = struct.iter_unpack(f"<{hop}h", pcm[:len(pcm) // (2 * hop) * (2 * hop)])
    return [10 * math.log10(max(1e-12, sum(x * x for x in chunk) / (hop * 32768**2))) for chunk in frames]


def speech_threshold(levels: list[float]) -> float:
    """Level (dBFS) above which a frame counts as voice: well over the clip's noise floor, not far under its peak."""
    if not levels:
        return 0.0
    ordered = sorted(levels)
    return max(ordered[len(ordered) // 10] + 12, ordered[-1] - 22)


def speech_bounds(levels: list[float], start: float, end: float, frame: float = 0.02,
                  gap: float = 0.35) -> tuple[float, float]:
    """Extend rough boundaries over nearby loud syllables, allowing short pauses inside a word."""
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
    i = max(0, math.ceil(lo / frame - n / 2))
    while (i + n / 2) * frame <= hi and i + n <= len(levels):
        centre = (i + n / 2) * frame
        level = sum(levels[i:i + n]) / n
        if best is None or level < best - 0.5 or (abs(level - best) <= 0.5 and abs(centre - expect) < abs(best_t - expect)):
            best, best_t = level, centre
        i += 1
    return round(best_t, 2)


def draft_spans(levels: list[float], weights: list[int], duration: float, frame: float = 0.02) -> list[tuple[float, float]]:
    """Estimate line windows from activity and pauses. Sound alone cannot say which words were spoken."""
    if not weights or not levels or max(levels) < -70:
        return []
    threshold = speech_threshold(levels)
    active = [i for i, v in enumerate(levels) if v >= threshold]
    # A constant sound bed can obscure the voice. In that case leave the whole range available to the editor.
    if len(active) < 3:
        active = list(range(len(levels)))
    start, end = active[0] * frame, min(duration, (active[-1] + 1) * frame)
    cuts, done = [start], 0
    unit = (end - start) / sum(weights)
    for i, weight in enumerate(weights[:-1]):
        done += weight
        expected = start + unit * done
        pause = find_pause(levels, start, end, expected, frame, search=min(0.65, unit * min(weight, weights[i + 1]) / 2))
        # Leave space for each neighbour even when several lines share one deep pause.
        cuts.append(max(expected - unit * weight * 0.4, min(expected + unit * weights[i + 1] * 0.4, pause)))
    cuts.append(end)
    spans = []
    for a, b in zip(cuts, cuts[1:]):
        local = [i for i in active if a <= (i + 0.5) * frame < b]
        if local:
            a, b = max(a, local[0] * frame), min(b, (local[-1] + 1) * frame)
        spans.append((round(a, 3), round(b, 3)))
    return spans


def motion(src: Path) -> list[float]:
    """Per-frame luma difference to the previous frame (YDIF, on a small proxy); index 0 is always 0."""
    result = subprocess.run([FFMPEG, "-hide_banner", "-nostats", "-i", str(src), "-map", "0:v:0", "-vf",
                          "scale=320:-2,signalstats,metadata=print:key=lavfi.signalstats.YDIF:file=-", "-an", "-f", "null", "-"],
                         capture_output=True, text=True, encoding="utf-8", errors="replace")
    if result.returncode:
        raise RuntimeError(f"could not measure motion of {src}: {result.stderr[-500:]}")
    return [float(v) for v in re.findall(r"YDIF=([0-9.]+)", result.stdout)]


def fps(src: Path) -> float:
    """The video stream's frame rate (Magi-2 renders 25 fps)."""
    rate = next(s for s in probe(src)["streams"] if s["codec_type"] == "video")["r_frame_rate"]
    num, den = (float(x) for x in rate.split("/"))
    return num / den


CUT_DIFF = 12.0        # media.motion (luma difference at 320 px) of a hard cut; motion inside a shot stays far lower
CUT_RISE = 3.0         # ... a cut stands this many times above the motion of the calmer side of it
CUT_OVER = 1.5         # ... and this many times above the busier side (a fast push can open the next shot)


def cut_peaks(diffs: list[float]) -> list[int]:
    """Frames that open a hard cut: a frame difference of at least CUT_DIFF, the highest within 3 frames, and
    above the median motion of the 6 frames on each side (CUT_RISE x the calmer side, CUT_OVER x the busier one,
    since the next shot may open on a fast push). The baseline is local, not the clip's median: in a long
    group with fast camera moves the clip median runs high, and a 5x-median rule missed a real cut (diff 30 at 9.9 s
    of a 22 s group)."""
    peaks = []
    for i in range(1, len(diffs)):
        d = diffs[i]
        if d < CUT_DIFF or d < max(diffs[max(1, i - 3):i + 4]):
            continue
        sides = [sorted(w)[len(w) // 2] if w else 0.0 for w in (diffs[max(1, i - 6):i], diffs[i + 2:i + 8])]
        if d >= CUT_RISE * min(sides) and d >= CUT_OVER * max(sides):
            peaks.append(i)
    return peaks


def motion_stats(src: Path) -> dict:
    """One scan for motion bounds, hard cuts and the periodic repeats seen in reference-mode video."""
    diffs = motion(src)
    rate = fps(src)
    if len(diffs) < 4:
        return {"start": 0.0, "end": duration(src), "dedup": False, "fps": rate, "cuts": []}
    body = sorted(diffs[1:])
    still = max(0.6, 0.15 * body[len(body) // 2])
    moving = [i for i, d in enumerate(diffs[1:], 1) if d >= still]
    # Look for a repeated frame every fourth frame (18 fps padded to 24, as HappyWan's reference mode did), not a stationary shot.
    repeated = [i for i, d in enumerate(diffs[1:], 1) if d < 0.2]
    periodic = sum(b - a == 4 for a, b in zip(repeated, repeated[1:]))
    return {"start": round((moving[0] - 1) / rate, 3) if moving else 0.0,
            "end": round(((moving[-1] + 1) if moving else len(diffs)) / rate, 3),
            "dedup": len(repeated) > 0.1 * len(body) and periodic >= len(repeated) / 2,
            "fps": rate,
            # hard cuts inside the clip: where a new composition starts (the model cut on its own, or the group
            # split missed a cut); the edit keeps each shot on one side of them
            "cuts": [round(i / rate, 3) for i in cut_peaks(diffs)]}
