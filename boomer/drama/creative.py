"""Prepare the sample, check render inputs and give the editor a readable shot list."""
from __future__ import annotations

import math
import re
from pathlib import Path

from boomer.drama import media
from boomer.drama.project import Project, read

GAME_NAME = "无尽冬日"


def spoken(text: str) -> str:
    return re.sub(r"[\W_]+", "", text)


def chars(line: str) -> int:
    return len(spoken(line))


def prepare_analysis(p: Project) -> dict:
    """The agent sees and hears the reference directly, on the same timeline."""
    out = {"assets": [a["path"] for a in p.assets()]}
    video = p.brief.get("sample_video")
    if video:
        src = Path(video)
        sheets = media.frame_sheets(src, p.path("analysis", "sample_frames"),
                                    p.path("analysis", "sample_sheets", "sample"))
        audio = media.audio_proxy(src, p.path("analysis", "sample_audio.wav"))
        out.update(sample_sheets=[str(f) for f in sheets], sample_audio=str(audio) if audio else None)
    return out


def check(p: Project) -> list[str]:
    """Only concrete input errors. Creative choices and timing targets are reviewed separately."""
    from boomer.drama import render
    s, errors = p.script(), []
    shots = s.get("shots", [])
    if not shots:
        return ["script has no shots"]
    for key in ("shots", "locations", "cast"):
        ids = [x.get("id") for x in s.get(key, [])]
        if any(not isinstance(i, str) or not i.strip() for i in ids):
            errors.append(f"{key}: missing id")
        elif len(set(ids)) != len(ids):
            errors.append(f"{key}: duplicate id")
    if errors:
        return errors
    assets = {a["id"] for a in p.assets()}
    cast = {c["id"] for c in s.get("cast", [])}
    locations = {loc["id"] for loc in s.get("locations", [])}
    for c in s.get("cast", []):
        if c.get("asset") not in assets:
            errors.append(f"cast {c['id']}: asset {c.get('asset')!r} not in brief")
    for x in shots:
        sid = x["id"]
        if x.get("location") and x["location"] not in locations:
            errors.append(f"{sid}: unknown location {x['location']}")
        for who in x.get("cast", []):
            if who not in cast:
                errors.append(f"{sid}: unknown cast {who}")
        for d in x.get("dialogue", []):
            if d.get("who") not in cast | {"extra"}:
                errors.append(f"{sid}: unknown speaker {d.get('who')!r}")
            if not chars(d.get("line", "")):
                errors.append(f"{sid}: empty line")
            at = d.get("at")
            length = x.get("seconds")
            length = render.gen_seconds(x) if isinstance(length, (int, float)) and length > 0 else render.GEN_MAX_SECONDS
            if at is not None and not (isinstance(at, list) and len(at) == 2
                                       and all(isinstance(v, (int, float)) and math.isfinite(v) for v in at)
                                       and 0 <= at[0] < at[1] <= length):
                errors.append(f"{sid}: dialogue at must be [start, end] seconds inside the take")
        for key in ("seconds", "window", "gen_seconds"):
            if key not in x and key != "seconds":
                continue
            value = x.get(key)
            if not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
                errors.append(f"{sid}: {key} must be a positive number")
            elif key == "gen_seconds" and not (render.GEN_MIN_SECONDS <= value <= render.GEN_MAX_SECONDS and int(value) == value):
                errors.append(f"{sid}: gen_seconds must be a whole number from {render.GEN_MIN_SECONDS} to {render.GEN_MAX_SECONDS}")
        if x.get("mode", "frames") not in ("frames", "reference"):
            errors.append(f"{sid}: unknown mode {x['mode']}")
    if not errors:
        errors += render.group_problems(s)
        errors += variant_problems(p)
    return errors


def variant_problems(p: Project) -> list[str]:
    """Check that reframing an existing film keeps the original content and music."""
    source = p.path("source_script.json")
    if not p.brief.get("variant_of") or not source.exists():
        return []

    def story(x: dict) -> tuple:
        return (x.get("location"), tuple(x.get("cast", [])), x.get("seconds"), x.get("music"),
                tuple((d.get("who"), d.get("speaker"), d.get("line")) for d in x.get("dialogue", [])))

    src, s = read(source), p.script()
    if [x["id"] for x in src["shots"]] != [x["id"] for x in s["shots"]]:
        return [f"variant of {p.brief['variant_of']}: shot ids or order changed"]
    errors = [f"{a['id']}: variant changed location, cast, duration, music or dialogue"
              for a, b in zip(src["shots"], s["shots"]) if story(a) != story(b)]
    if any(src.get("cover", {}).get(k) != s.get("cover", {}).get(k) for k in ("title", "subtitle")):
        errors.append("variant changed cover text")
    return errors


QUOTED = re.compile(r'[“「‘"]([^”」’"\n]+)[”」’"]')
SCREEN_WORDS = ("显示", "写着", "屏幕", "面板", "字样", "标着", "牌", "字幕", "弹出", "数字")


def notes(p: Project) -> list[str]:
    """Quick editing cues, never prerequisites for generation."""
    from boomer.drama import render
    s, out = p.script(), []
    shots = s["shots"]
    total = sum(x["seconds"] for x in shots)
    limit = p.brief["max_seconds"]
    if total > limit:
        out.append(f"planned {total:g}s, target {limit:g}s before checking the actual cut")
    if not any(GAME_NAME in d["line"] for x in shots for d in x.get("dialogue", [])):
        out.append(f"no line mentions 「{GAME_NAME}」")
    for group in render.clip_groups(s):
        seconds, _ = render.group_timing(group["shots"])
        if seconds > render.GROUP_MAX_SECONDS:
            out.append(f"{group['id']}: {seconds}s take, past generations over {render.GROUP_MAX_SECONDS}s have timed out")
    for x in shots:
        if not x.get("cast"):
            out.append(f"{x['id']}: no cast in frame -- keep an empty shot only if a shot with people can't show this")
        lines = [spoken(d["line"]) for d in x.get("dialogue", [])]
        if x.get("window") and sum(map(len, lines)) / 4 > x["window"]:
            out.append(f"{x['id']}: the dialogue may run past the {x['window']}s window")
        for field in ("video_prompt", "acting", "must_show"):
            raw = x.get(field, "")
            for m in QUOTED.finditer(raw):
                phrase = spoken(m[1])
                if phrase and not any(phrase in line for line in lines) and not any(
                        w in raw[max(0, m.start() - 8):m.start()] for w in SCREEN_WORDS):
                    out.append(f"{x['id']}: check {field} quote “{m[1]}” against dialogue")
    return out


SIZES = ("大远景", "中全景", "中近景", "大特写", "远景", "全景", "中景", "近景", "特写")
MOVES = {"推": "推", "拉": "拉", "摇": "摇", "移": "移", "跟": "跟", "升": "升", "降": "升", "手持": "手持", "环绕": "环绕", "甩": "摇"}


def shot_size(shot: dict) -> str:
    text = shot.get("shot", "")
    return next((k for k in SIZES if k in text), "?")


def camera_moves(shot: dict) -> set:
    text = shot.get("camera", "")
    return {v for k, v in MOVES.items() if k in text}


def script_markdown(s: dict) -> str:
    """One review table, including any optional story notes, without a separate approval document."""
    story = s.get("story") or []
    shots = s["shots"]
    seconds = sum(x["seconds"] for x in shots)
    rows = [f"# {s.get('title', '')}（{seconds:g}s）", s.get("logline", ""), ""]
    rows += [f"{i}. {line}" for i, line in enumerate(story if isinstance(story, list) else [story], 1)]
    rows += [f"- {item.get('shot', '')} 交代 {item.get('fact', '')}" for item in s.get("must_know") or []]
    rows += ["", "| 镜 | 秒 | 节拍 | 景别与运镜 | 画面 | 台词 | 配乐 |", "|---|---|---|---|---|---|---|"]
    names = {c["id"]: c.get("name", c["id"]) for c in s.get("cast", [])}
    for sh in shots:
        lines = " / ".join(f"{names.get(d['who']) or d.get('speaker') or d['who']}「{d['line']}」"
                           for d in sh.get("dialogue", []))
        picture = " ".join(sh[k] for k in ("must_show", "video_prompt", "logic") if sh.get(k))
        cells = [sh["id"], sh["seconds"], sh.get("beat", ""), f"{sh.get('shot', '')} {sh.get('camera', '')}",
                 picture, lines, sh.get("music", "suspense")]
        rows.append("| " + " | ".join(str(c).replace("|", "/").replace("\n", " ") for c in cells) + " |")
    cover = s.get("cover", {})
    rows += ["", f"**封面** {cover.get('title', '')} {cover.get('subtitle', '')}", s.get("review_notes", "")]
    return "\n".join(rows)
