"""Local listening material and editable subtitle timing. Only the listener supplies a verdict."""
from __future__ import annotations

from pathlib import Path

from boomer.drama import creative, media
from boomer.drama.project import Project, read, write


def _version(clip: Path) -> str:
    stat = clip.stat()
    return f"{stat.st_size}:{stat.st_mtime_ns}"


def lines(qa: dict) -> list[dict]:
    """A listener's corrections win, including an explicit empty list for a take with no dialogue."""
    return [dict(line) for line in qa.get("lines", qa.get("draft_lines", [])) if line.get("text")]


def prepare(p: Project, shot: dict, force: bool = False) -> dict:
    """Make or reuse the listening copy, sheet and timings. A new take invalidates the previous listen."""
    sid = shot["id"]
    clip = p.path("clips", f"{sid}.mp4")
    record = clip.with_suffix(".qa.json")
    sheet, audio = clip.with_suffix(".sheet.jpg"), clip.with_suffix(".audio.wav")
    old = read(record, {})
    source = _version(clip)
    same_take = source == old.get("source")
    expected = [(d.get("speaker") or d.get("who"), d["line"]) for d in shot.get("dialogue", [])]
    previous = [(d.get("who"), d["text"]) for d in old.get("draft_lines", [])]
    cached = same_take and sheet.exists() and (not old.get("audio") or audio.exists())
    if cached and not force and (expected == previous or not old.get("audio") or old.get("silent")):
        return old

    if not cached or force:
        info = media.probe(clip)
        seconds = float(info["format"]["duration"])
        media.sheet(clip, sheet, fps=2, columns=6, width=320)
        sound = media.audio_proxy(clip, audio, info=info)
    else:
        seconds, sound = old["clip_seconds"], audio
    levels = media.energy(sound) if sound else []
    weights = [max(1, creative.chars(text)) for _, text in expected]
    spans = media.draft_spans(levels, weights, seconds)
    draft = [{"who": who, "text": text, "start": a, "end": b}
             for (who, text), (a, b) in zip(expected, spans)]
    result = {
        "source": source, "clip_seconds": seconds, "sheet": sheet.relative_to(p.dir).as_posix(),
        "audio": audio.relative_to(p.dir).as_posix() if sound else None,
        "silent": max(levels, default=-120) < -70, "draft_lines": draft,
        "matches_script": None, "audio_issues": [],
    }
    # Old projects may only have hand-edited lines and best_in, with no file version.
    if same_take or "source" not in old:
        for key in ("lines", "best_in", "audio_issues"):
            if key in old:
                result[key] = old[key]
        if same_take and expected == previous:
            result["matches_script"] = old.get("matches_script")
    write(record, result)
    return result


def levels_for(p: Project, clip: Path, qa: dict) -> list[float]:
    """Reuse decoded audio for editing and cut checks, including jump cuts from the same source."""
    if qa.get("source") == _version(clip):
        if not qa.get("audio"):
            return []
        audio = p.path(qa["audio"])
        if audio.exists():
            return media.energy(audio)
    return media.energy(clip) if media.has_audio(clip) else []


def status(qa: dict) -> str:
    if not qa.get("audio"):
        return "无音轨"
    if qa.get("silent"):
        return "近静音"
    if qa.get("matches_script") is False or qa.get("audio_issues"):
        return "有差异"
    if qa.get("matches_script") is True:
        return "已核对"
    return "待听"
