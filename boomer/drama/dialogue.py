"""Local listening material and editable subtitle timing. Only the listener supplies a verdict."""
from __future__ import annotations

import difflib
from pathlib import Path

from boomer.drama import creative, media
from boomer.drama.project import Project, read, version, write


GAP = 0.2               # a pause longer than this between characters starts a new phrase (the aligner's step is
                        # 0.08 s; quick turns between speakers leave about 0.24 s)


def lines(qa: dict, timed: list[dict] | None = None) -> list[dict]:
    """A listener's corrections win, including an explicit empty list for a take with no dialogue; then the scripted
    lines at the times they were heard (`heard_lines`), then the draft placed by sound energy."""
    rows = qa["lines"] if "lines" in qa else timed or qa.get("draft_lines", [])
    return [dict(line) for line in rows if line.get("text")]


def heard(p: Project, sid: str, qa: dict) -> list[dict]:
    """The characters `listen` heard in this take with their times ([] when this take was not transcribed)."""
    found = read(p.path("clips", f"{sid}.asr.json"), {})
    return found.get("chars") or [] if found.get("source") == qa.get("source") else []


def heard_lines(shot: dict, chars: list[dict]) -> list[dict] | None:
    """The scripted lines at the times they were heard, or None when a line was not heard well enough to place it
    (under half of its characters). Sound energy alone cannot tell a voice from an engine or wind: its draft put
    lines up to 3 s off."""
    script = shot.get("dialogue", [])
    if not script or not chars:
        return None
    try:
        spans = align_lines([d["line"] for d in script], chars, least=0.5)
    except ValueError:
        return None
    if any(a >= b for a, b in spans):
        return None
    return [{"who": d.get("speaker") or d.get("who"), "text": d["line"], "start": a, "end": b}
            for d, (a, b) in zip(script, spans)]


def talk_seconds(line: dict, chars: list[dict]) -> float:
    """How long the line is actually spoken: its heard characters without the pauses between them (a line that waits
    for an action in the middle is not a slow line); the whole span when nothing was heard there."""
    runs = []
    for c in chars:
        if line["start"] - 0.05 <= (c["start"] + c["end"]) / 2 <= line["end"] + 0.05:
            if runs and c["start"] - runs[-1][1] <= GAP:
                runs[-1][1] = max(runs[-1][1], c["end"])
            else:
                runs.append([c["start"], c["end"]])
    talk = sum(b - a for a, b in runs)
    return min(talk, line["end"] - line["start"]) if talk > 0 else line["end"] - line["start"]


def align_lines(script_lines: list[str], chars: list[dict], least: float = 0.0) -> list[tuple[float, float]]:
    """Each scripted line's (start, end) from the ASR character times, matching the texts character by character.
    Characters heard in place of a line's own (a homophone or a particle: 了 heard as 啦) belong to that line, so a
    line whose last word was misheard still ends where the voice does. ValueError when a line is not in what was
    heard (or less than `least` of its characters are)."""
    said, times = [], []
    for c in chars:
        for ch in creative.spoken(c["text"]):
            said.append(ch)
            times.append((c["start"], c["end"]))
    owner = [k for k, line in enumerate(script_lines) for _ in creative.spoken(line)]
    script = "".join(creative.spoken(line) for line in script_lines)
    found: dict[int, list[int]] = {}
    exact: dict[int, int] = {}
    matcher = difflib.SequenceMatcher(None, script, "".join(said), autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for n in range(i2 - i1):
                found.setdefault(owner[i1 + n], []).append(j1 + n)
                exact[owner[i1 + n]] = exact.get(owner[i1 + n], 0) + 1
        elif tag == "replace" and len({owner[i] for i in range(i1, i2)}) == 1:
            found.setdefault(owner[i1], []).extend(range(j1, j2))
    spans = []
    for k, line in enumerate(script_lines):
        hits = found.get(k)
        if not hits or exact.get(k, 0) < least * creative.chars(line):
            raise ValueError(f"第 {k + 1} 句「{line}」在识别结果里找不到，请用 lines 或 times 写明时间")
        spans.append((times[min(hits)][0], times[max(hits)][1]))
    return spans


def prepare(p: Project, shot: dict, force: bool = False) -> dict:
    """Make or reuse the listening copy, sheet and timings. A new take invalidates the previous listen."""
    sid = shot["id"]
    clip = p.path("clips", f"{sid}.mp4")
    record = clip.with_suffix(".qa.json")
    sheet, audio = clip.with_suffix(".sheet.jpg"), clip.with_suffix(".audio.wav")
    old = read(record, {})
    source = version(clip)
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
    if same_take:
        for key in ("lines", "audio_issues"):
            if key in old:
                result[key] = old[key]
        if expected == previous:
            result["matches_script"] = old.get("matches_script")
    write(record, result)
    return result


def levels_for(p: Project, clip: Path, qa: dict) -> list[float]:
    """Reuse decoded audio for editing and cut checks, including jump cuts from the same source."""
    if qa.get("source") == version(clip):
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
