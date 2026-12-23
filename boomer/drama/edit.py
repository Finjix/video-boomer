"""The cut: edit decision list from script + clip QA, then the final render.

EDL rows: {"id", "clip", "source" (the clip version the row was timed on), "in", "out" (source seconds), "speed"
(pitch kept; includes the global FINAL_SPEED), "shot_speed" (the shot's own speed before FINAL_SPEED), "subs" (source
seconds), "music"}. `final` rebuilds the EDL when a clip, a listening or picture record, review/edl_overrides.json, the script or the
music library changed since, and does not export a cut over the length limit or with
shots nobody has listened to or looked at, nor write its EDL (`--unreviewed` exports one anyway, to see a draft).
The render keeps the EDL it exported as final/edl.json: the final review and `listen --final` read that copy.
A shot lasts frames(r) / FPS s on the timeline; every timeline computation goes through `frames()` so picture, sound,
subtitles and music stay in sync.

Audio pass: per-shot dialogue levelled to the same loudness, BGM sections by mood with fades and ducking under speech,
two-pass loudness normalisation to -12 LUFS. Video pass: the 720p clips' used frames upscaled 2x (boomer.drama.upscale),
24 fps CFR (Seedance 2.6's own rate), ASS subtitles (Source Han Sans SC Heavy, styled after the sample), the warning
overlay, and the cover -- a frame of the cut with the title drawn on (make_cover) -- as one frame at the head and as
the embedded thumbnail. H.264 CRF 22, 2K (2560x1440 / 1440x2560), AAC 192 kbps 44.1 kHz.
"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from boomer.drama import creative, dialogue, look, media, upscale
from boomer.drama.project import ASSETS, Project, read, version, write

FPS = 24                       # Seedance 2.6 renders 24 fps; the cut keeps that rate
SAMPLE_RATE = 44100
X264_PRESET = os.getenv("VIDEO_BOOMER_X264_PRESET", "slow")     # the tests encode with a fast one
FONT_DIR = ASSETS / "fonts" / "source-han-sans-sc"
FONT_NAME = "Source Han Sans SC Heavy"
# calibrated against the sample: 8 glyphs = 526 px wide at 1920x1080, glyph bottom at y=894; the subtitles keep that
# 1080p layout (PlayRes) and libass scales them to the 2K frame
SUB_LAYOUT = {"16:9": (1920, 1080), "9:16": (1080, 1920)}
SUB_STYLE = {"16:9": {"size": 96, "margin_v": 172, "max_chars": 16, "outline": 3, "shadow": 2},
             "9:16": {"size": 96, "margin_v": 306, "max_chars": 11, "outline": 3, "shadow": 2}}
WARNING = {"16:9": ASSETS / "overlay" / "warning_16x9.png", "9:16": ASSETS / "overlay" / "warning_9x16.png"}
DIALOGUE_LUFS = -16.0
AMBIENT_LUFS = -26.0           # shots without lines: their wind/room sound stays a bed under the music
BGM_GAIN_DB = -9.0             # music bed ~10 dB under dialogue, ducked further while someone speaks
TARGET_LUFS, TARGET_TP = -12.0, -1.5
FINAL_SPEED = 1.1              # the whole cut plays at 1.1x (picture and dialogue, pitch kept; music keeps its tempo)
TARGET_CPS = 4.8               # characters per second of dialogue, excluding gaps between lines
                               # before FINAL_SPEED, i.e. ~5.3 c/s heard; generated speech runs ~4-5 c/s
MAX_SPEED = 1.55               # automatic speed ceiling, including FINAL_SPEED
POST = 0.25                    # at least this much after the voice dies away before a cut (when the clip has it)
TAIL_KEEP = 2.5                # the generated clip is used as it is, from its first moving frame: a dialogue shot only
                               # loses what lingers more than this after the last word, and every shot ends on its
                               # last moving frame (a frozen tail reads as a stall before the cut)
AUDIO_TAIL = 0.3               # L-cut: a shot's sound may run this far past its picture, fading under the next shot
SR_HANDLE = 0.2                # seconds upscaled on each side of a trim, so a nudged in/out reuses the 2x frames


def _q(t: float) -> float:
    """Snap a time to the FPS frame grid."""
    return round(round(t * FPS) / FPS, 4)


def frames(r: dict) -> int:
    """Timeline length of a row in frames."""
    return max(1, round((r["out"] - r["in"]) / r.get("speed", 1.0) * FPS))


def span(r: dict) -> float:
    return frames(r) / FPS


def has_speech(r: dict) -> bool:
    """A take can have speech even when its scripted subtitles have been rejected."""
    return bool(r.get("subs") or r.get("qa", {}).get("speech_seconds", r.get("voice")))


PUNCTUATION = r"(?:(?<!\d)[,.:]|[,.:](?!\d)|[，。！？、；：!?;~…])"       # 3.5, 1:30 and 1,000 are numbers, kept whole


def clean_text(text: str) -> str:
    text = re.sub(r"[“”\"'《》【】()（）]", "", text.strip())
    return re.sub(rf"(?:{PUNCTUATION}|\s)+", " ", text).strip()


def split_line(text: str, max_chars: int) -> list[str]:
    """One subtitle per line; long lines split at a space nearest the middle, else in half (never inside a number or
    a Latin word)."""
    if len(text) <= max_chars:
        return [text]
    spaces = [i for i, ch in enumerate(text) if ch == " "]
    whole = [i for i in range(1, len(text)) if not re.fullmatch(r"[A-Za-z0-9.,:%]{2}", text[i - 1:i + 1])]
    cut = min(spaces or whole or [len(text) // 2], key=lambda i: abs(i - len(text) / 2))
    left, right = text[:cut].strip(), text[cut:].strip()
    return split_line(left, max_chars) + split_line(right, max_chars)


def merge_clauses(sentences: list[list[str]], limit: int = 10) -> list[str]:
    """The clauses of a line as subtitles: neighbours share one while together they stay within `limit` characters.
    As few subtitles as that allows, broken at the end of a sentence where there is a choice (「又被骗了！走，砍树去！」
    breaks before 走, not after it), then as even as possible."""
    clauses = [(c, k == len(s) - 1) for s in ([c for c in s if c] for s in sentences) for k, c in enumerate(s)]
    best = [((0, 0, 0), [])]                    # for the first n clauses: (subtitles, breaks inside a sentence, unevenness)
    for n in range(1, len(clauses) + 1):
        options = []
        for a in range(n):
            text = " ".join(c for c, _ in clauses[a:n])
            if n - a > 1 and len(text) > limit + 1:
                continue
            (count, inside, uneven), parts = best[a]
            options.append(((count + 1, inside + (not clauses[n - 1][1]), uneven + len(text) ** 2), parts + [text]))
        best.append(min(options, key=lambda o: o[0]))
    return best[-1][1]


def subtitle_parts(text: str, max_chars: int) -> list[str]:
    """A spoken line as the subtitles it is shown in, punctuation left out."""
    sentences = [clean_text(x).split(" ") for x in re.split(r"(?<=[。！？!?；])", text)]
    return [q for c in merge_clauses(sentences) for q in split_line(c, max_chars) if q]


def part_starts(parts: list[str], chars: list[dict], line: dict) -> list[float] | None:
    """When each subtitle after the first starts being spoken, from the heard characters inside the line; None when
    they do not place every part."""
    inside = [c for c in chars if line["start"] - 0.05 <= (c["start"] + c["end"]) / 2 <= line["end"] + 0.05]
    try:
        spans = dialogue.align_lines(parts, inside, least=0.5) if len(parts) > 1 else []
    except ValueError:
        return None
    return [a for a, _ in spans[1:]]


# ---------------------------------------------------------------- EDL

SHOUT_CHARS = 6                # a line of at most this many characters ending in ！ is a shout ("坐稳了！"): drawn out on
                               # purpose, so it is left out of the pace (sped up for pace it reads as fast-forward)


def _shout(text: str) -> bool:
    return text.rstrip()[-1:] in ("！", "!") and creative.chars(text) <= SHOUT_CHARS


WORD_EDGE = 0.3                # a voice may start and die away this far outside the times its characters were heard at


def speech_speed(lines: list[dict]) -> float:
    """Local speech pace before the global speed change, over the seconds actually spoken (`talk`). Shouts keep their
    delivery."""
    lines = [l for l in lines if not _shout(l["text"])]
    talk = sum(l.get("talk", l["end"] - l["start"]) for l in lines)
    chars = sum(creative.chars(l["text"]) for l in lines)
    if talk <= 0 or not chars:
        return 1.0
    return min(MAX_SPEED / FINAL_SPEED, round(max(1.0, TARGET_CPS * talk / chars), 3))


OVERRIDES = {"in", "out", "speed", "segments", "keep", "music"}


def read_overrides(p: Project) -> dict:
    """review/edl_overrides.json, with its shot ids and fields checked: a misspelt one would silently do nothing."""
    found = read(p.path("review", "edl_overrides.json"), {})
    ids = {x["id"] for x in p.script()["shots"]}
    problems = [f"没有 {sid} 这个镜头" for sid in found if sid not in ids]
    for sid, fields in found.items():
        unknown = sorted(set(fields) - OVERRIDES) if isinstance(fields, dict) else []
        problems += [f"{sid} 要写成 {{字段: 值}}"] if not isinstance(fields, dict) else []
        problems += [f"{sid} 的 {', '.join(unknown)} 不认识"] if unknown else []
    if problems:
        raise ValueError(f"review/edl_overrides.json：{'；'.join(problems)}。可用字段 {', '.join(sorted(OVERRIDES))}")
    return found


def build_edl(p: Project, save: bool = True) -> dict:
    """Time the cut from source dialogue and motion. Apply persistent editorial overrides last. A take the picture
    review has not passed is trimmed off a burned-in subtitle at its head or tail when no speech is lost (unless the
    overrides set the trim). `save` False plans the cut without writing edl.json."""
    s = p.script()
    style = SUB_STYLE[p.brief["aspect"]]
    overrides = read_overrides(p)
    rows = []
    for shot in s["shots"]:
        sid = shot["id"]
        clip = p.path("clips", f"{sid}.mp4")
        if not clip.exists():
            raise FileNotFoundError(f"{sid}: clip missing")
        qa = dialogue.prepare(p, shot)
        dur = qa["clip_seconds"]
        motion = media.motion_stats(clip)
        src = read(clip.with_suffix(".src.json"), {})
        lead_in = 0.0 if src.get("index") else 0.1      # a take's first shot opens with a few settling frames
        still_end = min(dur, motion["end"])
        first = max(0.0, min(max(lead_in, motion["start"]), still_end - 1 / FPS))
        chars = dialogue.heard(p, sid, qa)
        timed = dialogue.heard_lines(shot, chars)
        lines = dialogue.lines(qa, timed)
        for l in lines:
            l["talk"] = dialogue.talk_seconds(l, chars)
        levels = dialogue.levels_for(p, clip, qa) if lines else []
        status = dialogue.status(qa)
        issues = list(qa.get("audio_issues") or [])
        captions = lines
        if lines and qa.get("matches_script") is False and "lines" not in qa:
            captions = []
            issues.append("已停用与实听不符的脚本字幕，请在 lines 填写实际对白")
        if shot.get("dialogue") and not lines:
            print(f"warning: {sid} has scripted dialogue but no usable lines ({status})")
        elif status == "有差异":
            print(f"warning: {sid} {status} {issues}")
        speed = 1.0
        voice = None
        if lines:
            v0, v1 = min(l["start"] for l in lines), max(l["end"] for l in lines)
            if "lines" not in qa:
                heard = v0, v1
                v0, v1 = media.speech_bounds(levels, v0, v1)
                if timed:               # the words are placed: only their ring is added, not a whole engine or wind
                    v0, v1 = max(v0, heard[0] - WORD_EDGE), min(v1, heard[1] + WORD_EDGE)
            v0, v1 = max(0, v0), min(dur, v1)
            voice = [v0, v1]
            # Speech takes priority even when the first syllable precedes the first moving frame.
            a = max(0, min(first, v0 - 0.05))
            b = min(dur, max(min(still_end, v1 + TAIL_KEEP), v1 + POST))
            speed = speech_speed(captions)
        else:
            a, b = first, still_end
        a, b = one_side_of_cuts(sid, a, b, motion.get("cuts", []), voice)
        seen = read(look.record_path(p, sid), {})
        current = seen.get("source") == version(clip)
        override = dict(overrides.get(sid, {}))
        if current and look.status(seen) != "画面已看" and not {"in", "out", "segments", "keep"} & set(override):
            a, b = off_subtitles(sid, a, b, look.spans(seen, ("subtitle",), pad=0.25), voice)
        base = {"id": sid, "clip": f"clips/{sid}.mp4", "source": version(clip), "in": a, "out": b, "speed": speed,
                "audio_end": dur, "voice": voice, "motion": motion, "music": shot.get("music", "suspense"),
                "qa": {"status": status, "matches_script": qa.get("matches_script"), "audio_issues": issues,
                       "picture": look.status(seen) if current else "画面待看",
                       "picture_issues": list(seen.get("picture_issues") or []) if current else []}}
        segments = override.pop("segments", None)          # [[in, out], ...]: jump cuts inside one clip
        base.update(override)
        keep = override.get("keep")     # [a, b] source seconds the cut holds whole: the shot's plot action (must_show)
        if keep and segments:
            print(f"warning: {sid}: keep is ignored with segments; put the action inside one of the segments")
        elif keep:
            lo, hi = max(float(keep[0]), 0.0), min(float(keep[1]), dur)
            base["in"], base["out"] = min(base["in"], lo), max(base["out"], hi)
            base["keep"] = [round(lo, 3), round(hi, 3)]
        base["shot_speed"] = base["speed"]
        base["speed"] = round(base["speed"] * FINAL_SPEED, 4)
        pieces = [dict(base, id=f"{sid}.{k + 1}", **{"in": x, "out": y}) for k, (x, y) in enumerate(segments)] if segments else [base]
        for row in pieces:
            row["in"], row["out"] = _q(max(0, row["in"])), _q(min(row["out"], dur))
            if row["in"] >= row["out"] or row["speed"] <= 0:
                raise ValueError(f"{row['id']}: invalid trim or speed, check review/edl_overrides.json")
            crossed = [c for c in motion.get("cuts", []) if row["in"] + 1e-3 < c < row["out"] - 1e-3]
            if crossed:
                print(f"warning: {row['id']}: the trim {row['in']:.2f}-{row['out']:.2f}s crosses a hard cut inside the "
                      f"clip at {crossed}s (a few frames of another composition read as a jump) -- move in/out to one side")
            talk = sum(l["talk"] * max(0, min(l["end"], row["out"]) - max(l["start"], row["in"]))
                       / max(1e-3, l["end"] - l["start"]) for l in lines)
            row["qa"] = dict(base["qa"], speech_seconds=round(talk, 4))
            subs = []
            for l in captions:
                parts = subtitle_parts(l["text"], style["max_chars"])
                if not parts or l["end"] <= row["in"] or l["start"] >= row["out"]:
                    continue
                starts = part_starts(parts, chars, l)
                start, stop = max(row["in"], l["start"] - 0.1), min(row["out"], l["end"] + 0.15)
                total = sum(len(x) for x in parts)
                room = min(0.3, (stop - start) / len(parts))
                cuts, done = [start], 0
                for k, part in enumerate(parts[:-1]):       # as the next part is spoken, else where the voice pauses
                    done += len(part)
                    expect = l["start"] + (l["end"] - l["start"]) * done / total
                    pause = starts[k] - 0.05 if starts else media.find_pause(levels, l["start"], l["end"], expect)
                    latest = stop - (len(parts) - len(cuts)) * room
                    cuts.append(min(latest, max(cuts[-1] + room, pause)))
                cuts.append(stop)
                for k, part in enumerate(parts):
                    subs.append({"text": part, "start": round(cuts[k], 2), "end": round(cuts[k + 1], 2)})
            row["subs"] = subs
            rows.append(row)
    unseen = list(dict.fromkeys(r["id"].split(".")[0] for r in rows if r["qa"]["picture"] == "画面待看"))
    if unseen:
        print(f"warning: 画面待看 {', '.join(unseen)} -- run look, then note picture_ok / picture_issues")
    for sid in dict.fromkeys(r["id"].split(".")[0] for r in rows if r["qa"]["picture"] == "画面有问题"):
        mine = [r for r in rows if r["id"].split(".")[0] == sid]
        seen = read(look.record_path(p, sid), {})
        # hint times are rounded to 0.01 s and rows sit on the frame grid: half a frame of tolerance either side
        inside = [f"{x:.2f}-{y:.2f}s" for x, y in look.spans(seen, look.AVOID)
                  if any(x < r["out"] - 0.5 / FPS and y > r["in"] + 0.5 / FPS for r in mine)]
        print(f"warning: {sid} 画面有问题 {mine[0]['qa']['picture_issues'] or '（没写问题）'}"
              + (f"；剪进去的部分还有提示过的 {', '.join(inside)}" if inside else ""))
    edl = {"shots": rows, "cover_frame": bool(s.get("cover"))}
    # a reviewer's speed or out-point is final; a shot whose override only moves the in-point still gets fitted
    fixed = {sid for sid, o in overrides.items() if {"speed", "out", "segments"} & set(o)}
    _fit(p, edl, keep={r["id"] for r in rows if r["id"].split(".")[0] in fixed})
    edl["bgm"] = plan_bgm(p, edl)
    edl["inputs"] = inputs(p)
    if save:
        write(p.path("edl.json"), edl)
    return edl


def _digest(value) -> str:
    import hashlib
    return hashlib.sha1(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()[:12]


def inputs(p: Project) -> dict:
    """What the cut is built from, as short digests: each shot's clip, listening record and picture verdict, the
    overrides, the script, the music library and the global speed."""
    def file(path: Path):
        return version(path) if path.exists() else None

    shots = {}
    for x in p.script()["shots"]:
        clip = p.path("clips", f"{x['id']}.mp4")
        qa = read(clip.with_suffix(".qa.json"), {})
        seen = read(look.record_path(p, x["id"]), {})
        chars = dialogue.heard(p, x["id"], qa)
        shots[x["id"]] = _digest([file(clip),
                                  {k: qa.get(k) for k in ("source", "lines", "draft_lines", "matches_script", "audio_issues")},
                                  {k: seen.get(k) for k in ("source", "picture_ok", "picture_issues")},
                                  look.spans(seen, ("subtitle",)), *([chars] if chars else [])])
    return {"shots": shots, "overrides": file(p.path("review", "edl_overrides.json")),
            "script": _digest(p.script()), "music": file(bgm_dir(p) / "library.json"),
            "speed": FINAL_SPEED}


def off_subtitles(sid: str, a: float, b: float, spans: list[tuple[float, float]], voice: list | None) -> tuple[float, float]:
    """Move the trim [a, b] off a burned-in subtitle that covers its start or end, when no speech is lost and at
    least half a second is left."""
    for x, y in spans:
        if x <= a < y and (voice is None or y <= voice[0]) and b - y >= 0.5:
            print(f"note: {sid}: the cut starts at {y:.2f}s, after the subtitle the model drew ({x:.2f}-{y:.2f}s)")
            a = y
        if x < b <= y and (voice is None or x >= voice[1]) and x - a >= 0.5:
            print(f"note: {sid}: the cut ends at {x:.2f}s, before the subtitle the model drew ({x:.2f}-{y:.2f}s)")
            b = x
    return a, b


def stale_reasons(p: Project, edl: dict) -> list[str]:
    """Why edl.json no longer matches the project: a clip, a listening record or a picture verdict changed since it
    was built, or the overrides, the script (shots, cover), the music library or the global speed."""
    old, now = edl.get("inputs") or {}, inputs(p)
    out = []
    for sid, digest in now["shots"].items():
        if (old.get("shots") or {}).get(sid) != digest:
            clip = p.path("clips", f"{sid}.mp4")
            rows = [r for r in edl["shots"] if r["id"].split(".")[0] == sid]
            new = not rows or not clip.exists() or rows[0].get("source") != version(clip)
            out.append(f"{sid} {'换了片段' if new else '的听审或看片记录变了'}")
    for key, label in (("overrides", "review/edl_overrides.json 改了"), ("script", "script.json 改了"),
                       ("music", "配乐库改了"), ("speed", "全片倍速改了")):
        if old.get(key) != now[key]:
            out.append(label)
    return out


def unreviewed(edl: dict) -> list[str]:
    """Shots nobody has listened to (with sound) or looked at in their current take."""
    out = []
    for r in edl["shots"]:
        sid = r["id"].split(".")[0]
        if r["qa"]["status"] == "待听":
            out.append(f"{sid} 待听")
        if r["qa"]["picture"] == "画面待看":
            out.append(f"{sid} 画面待看")
    return list(dict.fromkeys(out))


def one_side_of_cuts(sid: str, a: float, b: float, cuts: list[float], voice: list | None) -> tuple[float, float]:
    """Keep the trim [a, b] on one side of every hard cut inside the clip. A generation sometimes cuts on its own
    near its end, or a group split misses a cut by a few frames; those frames of another composition read as the
    picture jumping. The side with more of the line wins (more of the shot when nobody speaks); a word that runs
    past the cut is still heard through the L-cut tail."""
    for c in sorted(cuts):
        if not a + 1e-3 < c < b - 1e-3:
            continue
        lo, hi = voice or (a, b)
        before, after = max(0.0, min(hi, c) - max(lo, a)), max(0.0, min(hi, b) - max(lo, c))
        if voice and lo < c < hi:
            print(f"warning: {sid}: hard cut inside the line at {c:.2f}s ({lo:.2f}-{hi:.2f}s) -- the cut keeps the "
                  f"{'start' if before >= after else 'end'}; listen to it, reshoot the shot if a word is lost")
        a, b = (a, c) if before >= after else (c, b)
    return a, b


def total_seconds(edl: dict) -> float:
    count = int(bool(edl.get("cover_frame"))) + sum(frames(r) for r in edl["shots"])
    return count / FPS


def natural_seconds(edl: dict) -> float:
    """The cut's length before the global FINAL_SPEED (without the cover frame): what the length limit is for."""
    return sum((r["out"] - r["in"]) / r.get("speed", 1.0) for r in edl["shots"]) * FINAL_SPEED


def over_limit(p: Project, edl: dict) -> float:
    """Timeline seconds the cut must lose to be within the length limit, at least a frame (0: it is within)."""
    over = (natural_seconds(edl) - p.max_seconds) / FINAL_SPEED
    return max(over, 1 / FPS) if over > 1e-3 else 0.0


def _fit(p: Project, edl: dict, keep: set = frozenset()) -> None:
    """Keep the cut under the limit: speed dialogue up further (to MAX_SPEED at most), then shorten silent shots, then tails.
    Shots in `keep` (reviewer overrides) are left alone."""
    over = over_limit(p, edl)
    if over <= 0:
        return
    talk = [r for r in edl["shots"] if has_speech(r) and r["id"] not in keep]
    talk_len = sum(span(r) for r in talk)
    if talk_len:
        factor = talk_len / max(talk_len - over, 0.1)          # scale every dialogue shot alike, each capped
        for r in talk:
            r["speed"] = round(min(MAX_SPEED, max(r.get("speed", 1.0), r.get("speed", 1.0) * factor)), 4)
            r["shot_speed"] = round(r["speed"] / FINAL_SPEED, 4)
    for silent_first in (True, False):
        for r in sorted(edl["shots"], key=lambda r: -span(r)):
            over = over_limit(p, edl)
            if over <= 0:
                return
            if r["id"] in keep or (silent_first and has_speech(r)):
                continue
            last_word = max([x["end"] for x in r["subs"]] + [(r.get("voice") or [0, 0])[1]])
            floor = max(r["in"] + 1.0, last_word + POST, float((r.get("keep") or [0, 0])[1]))
            new_out = max(floor, r["out"] - over * r.get("speed", 1.0))
            if new_out < r["out"]:          # only ever shorten: a floor past the current out-point must not lengthen it
                r["out"] = _q(new_out)
    if over_limit(p, edl) > 0:
        print(f"warning: the cut is {natural_seconds(edl):.1f}s before the {FINAL_SPEED}x speed-up, over the "
              f"{p.max_seconds:g}s limit: only a draft can be exported; drop or "
              f"shorten shots in review/edl_overrides.json, or cut the script")


def bgm_dir(p: Project) -> Path:
    """Music is chosen per project: the user's tracks, or free/open-licensed ones fetched for this ad, in NAME/bgm/."""
    return p.path("bgm")


def library(p: Project) -> list[dict]:
    tracks = read(bgm_dir(p) / "library.json", [])
    return [x for x in tracks if (bgm_dir(p) / x.get("file", "")).is_file()]


def plan_bgm(p: Project, edl: dict) -> list[dict]:
    """Group consecutive shots by music mood into timeline sections and pick a track for each from NAME/bgm/."""
    tracks = library(p)
    missing = [x.get("file", "?") for x in read(bgm_dir(p) / "library.json", []) if x not in tracks]
    if missing:
        print(f"warning: {bgm_dir(p) / 'library.json'} 里的 {', '.join(missing)} 不在文件夹里，不会用到")
    if not tracks and any(r.get("music") != "silence" for r in edl["shots"]):
        print(f"warning: no music in {bgm_dir(p)}; find and download licensed tracks yourself unless the user gave some, and list them in library.json")
    t = 1 / FPS if edl.get("cover_frame") else 0.0
    sections = []
    for r in edl["shots"]:
        mood = r.get("music") or "suspense"
        if sections and sections[-1]["mood"] == mood:
            sections[-1]["end"] = round(t + span(r), 3)
        else:
            sections.append({"mood": mood, "start": round(t, 3), "end": round(t + span(r), 3)})
        t += span(r)
    used: dict[str, int] = {}
    for sec in sections:
        pool = [x for x in tracks if x["mood"] == sec["mood"]] or ([] if sec["mood"] == "silence" else tracks)
        if sec["mood"] == "silence" or not pool:
            sec["track"] = None
            continue
        pick = pool[used.get(sec["mood"], 0) % len(pool)]
        used[sec["mood"]] = used.get(sec["mood"], 0) + 1
        sec.update(track=pick["file"], offset=pick.get("offset", 0.0), gain_db=pick.get("gain_db", 0.0),
                   license=pick.get("license"), title=pick.get("title"), artist=pick.get("artist"))
    return sections


# ---------------------------------------------------------------- subtitles

def _ts(t: float, end: bool = False) -> str:
    """ASS time in centiseconds; an end time rounds down, so a subtitle never spills onto the next shot's first frame."""
    cs = int(t * 100 + 1e-6) if end else int(round(t * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


MIN_SUB = 0.5          # a shorter subtitle flashes by: it is stretched into the quiet around it, inside its shot


def subtitle_events(edl: dict) -> list[tuple[float, float, str]]:
    events = []
    t0 = 1 / FPS if edl.get("cover_frame") else 0.0
    for r in edl["shots"]:
        speed = r.get("speed", 1.0)
        # Leave a frame at the cut for the subtitle renderer. Even a short interjection needs an event.
        hi = t0 + max(1 / FPS, span(r) - 1.5 / FPS)
        shot = []
        for sub in r["subs"]:
            a = t0 + max(0.0, (sub["start"] - r["in"]) / speed)
            b = min(hi, t0 + (sub["end"] - r["in"]) / speed)
            if b > a:
                shot.append([a, b, sub["text"]])
        # Split overlapping subtitle handles at their midpoint, then grow into free space only.
        for left, right in zip(shot, shot[1:]):
            if left[1] > right[0]:
                left[1] = right[0] = (left[1] + right[0]) / 2
        for k, e in enumerate(shot):
            nxt = shot[k + 1][0] if k + 1 < len(shot) else hi
            prev = shot[k - 1][1] if k else t0
            e[1] = min(nxt, max(e[1], e[0] + MIN_SUB))
            e[0] = max(prev, min(e[0], e[1] - MIN_SUB))
            if e[1] > e[0]:
                events.append(tuple(e))
        t0 += span(r)
    return events


def write_subs(p: Project, edl: dict) -> tuple[Path, Path]:
    w, h = SUB_LAYOUT[p.brief["aspect"]]
    st = SUB_STYLE[p.brief["aspect"]]
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {w}
PlayResY: {h}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Sub,{FONT_NAME},{st['size']},&H00FFFFFF,&H00FFFFFF,&H00000000,&H90000000,0,0,0,0,100,100,0,0,1,{st['outline']},{st['shadow']},2,60,60,{st['margin_v']},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    events = subtitle_events(edl)
    lines = [f"Dialogue: 0,{_ts(a)},{_ts(b, end=True)},Sub,,0,0,0,,{text}" for a, b, text in events]
    srt = []
    def f(t: float) -> str:                   # round to whole ms first, so 17.9996 s reads 00:00:18,000 (not 17,000)
        ms = int(round(t * 1000))
        return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"
    for n, (a, b, text) in enumerate(events, 1):
        srt.append(f"{n}\n{f(a)} --> {f(b)}\n{text}\n")
    ass = write(p.path("final", "subs.ass"), header + "\n".join(lines) + "\n")
    srt_path = write(p.path("final", f"{p.name}.srt"), "\n".join(srt))
    return ass, srt_path


# ---------------------------------------------------------------- render

def loudness(path: Path, extra: list | None = None) -> dict:
    args = [media.FFMPEG, "-hide_banner", "-nostats", *(extra or []), "-i", str(path), "-map", "0:a:0", "-af",
            f"loudnorm=I={TARGET_LUFS}:TP={TARGET_TP}:LRA=11:print_format=json", "-f", "null", "-"]
    out = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace").stderr
    a, b = out.rfind("{"), out.rfind("}")
    if a < 0 or b < a:
        raise ValueError(f"loudnorm printed no measurement for {path} {extra or ''}")
    return json.loads(out[a:b + 1])


MIN_MEASURE = 3.0      # loudnorm prints no JSON for very short input (a sub-1 s jump-cut piece): measure >= 3 s around it


def _measure_window(clip: Path, a: float, b: float) -> list[str]:
    """-ss/-t for measuring the [a, b] part of a clip, widened to MIN_MEASURE seconds inside the clip."""
    length = b - a
    if length >= MIN_MEASURE:
        return ["-ss", str(a), "-t", str(length)]
    dur = media.duration(clip)
    length = min(MIN_MEASURE, dur)
    start = max(0.0, min(a - (length - (b - a)) / 2, dur - length))
    return ["-ss", f"{start:.3f}", "-t", f"{length:.3f}"]


def _tempo(speed: float) -> str:
    return f",atempo={speed:.4f}" if abs(speed - 1.0) > 1e-3 else ""


def render_audio(p: Project, edl: dict) -> Path:
    shots = edl["shots"]
    head = 1 / FPS if edl.get("cover_frame") else 0.0
    inputs, chains, labels = [], [], []
    t0 = head
    speech = [(a, b) for a, b, _ in subtitle_events(edl)]

    def measure(r: dict) -> dict | None:              # every shot's loudness, measured side by side
        clip = p.path(r["clip"])
        return loudness(clip, _measure_window(clip, r["in"], r["out"])) if media.has_audio(clip) else None
    with ThreadPoolExecutor(max_workers=8) as pool:
        levels = list(pool.map(measure, shots))
    for i, r in enumerate(shots):
        clip = p.path(r["clip"])
        d = span(r)
        speed = r.get("speed", 1.0)
        last = i == len(shots) - 1
        tail = 0.0 if last else AUDIO_TAIL
        src_end = min(r.get("audio_end", r["out"] + tail * speed), r["out"] + tail * speed)
        ext = round((src_end - r["in"]) / speed, 4)               # timeline length including the L-cut tail
        m = levels[i]
        if m is not None:
            target, cap = (DIALOGUE_LUFS, 12.0) if has_speech(r) else (AMBIENT_LUFS, 3.0)
            if r.get("voice") and not r["subs"] and has_speech(r):
                start, end = r["voice"]
                speech.append((t0 + max(0, (start - r["in"]) / speed), t0 + min(d, (end - r["in"]) / speed)))
            gain = target - float(m["input_i"]) if m["input_i"] not in ("-inf", "inf") else 0.0
            gain = max(-18.0, min(gain, cap))
            inputs += ["-i", str(clip)]
            idx = inputs.count("-i") - 1
            # the tail fades out under the next shot, but only once the voice has stopped: a last word that runs past
            # the picture is heard whole (not for a jump-cut piece, whose shot's voice goes on in a later piece)
            v_end = (r.get("voice") or [0, 0])[1]
            hold = max(d, min(ext - 0.06, (v_end - r["in"]) / speed + 0.02)) if v_end <= src_end else d
            fade = max(0.03, ext - hold) if ext > d + 0.02 else 0.03
            fade_filter = "" if last else f"afade=t=out:st={max(0, ext - fade):.4f}:d={fade:.4f},"
            chains.append(f"[{idx}:a]atrim=start={r['in']}:end={src_end},asetpts=PTS-STARTPTS{_tempo(speed)},"
                          f"aresample={SAMPLE_RATE},aformat=sample_fmts=fltp:channel_layouts=stereo,volume={gain:.2f}dB,"
                          f"afade=t=in:d=0.015,{fade_filter}"
                          f"adelay={int(round(t0 * 1000))}:all=1[d{i}]")
            labels.append(f"[d{i}]")
        t0 += d
    total = total_seconds(edl)
    # a full-length silent bed as the first input fixes the mix length (apad after a delayed amix is unreliable)
    chains.append(f"anullsrc=r={SAMPLE_RATE}:cl=stereo,atrim=duration={total:.4f}[dbase]")
    labels.insert(0, "[dbase]")
    windows = "+".join(f"between(t,{a - 0.05:.2f},{b + 0.1:.2f})" for a, b in speech if a < b) or "0"
    chains.append(f"{''.join(labels)}amix=inputs={len(labels)}:normalize=0:duration=first,asplit=2[dlg][key0]")
    chains.append(f"[key0]volume='if({windows},1,0)':eval=frame[key]")    # duck the music for speech only
    music = []
    sections = edl.get("bgm") or []
    for j, sec in enumerate(sections):
        if not sec.get("track"):
            continue
        track = bgm_dir(p) / sec["track"]
        # Crossfade neighbouring tracks, never into an explicitly unscored scene.
        start = sec["start"] - (0.2 if j and sections[j - 1].get("track") else 0.0)
        end = sec["end"] + (0.3 if j + 1 < len(sections) and sections[j + 1].get("track") else 0.0)
        start = max(0.0, start)
        length = end - start
        short = media.duration(track) < sec.get("offset", 0) + length          # it would run out inside its section
        inputs += [*(["-stream_loop", "-1"] if short else []), "-i", str(track)]
        idx = inputs.count("-i") - 1
        if short:
            print(f"note: {sec['track']} 不够 {sec['start']:.1f}-{sec['end']:.1f}s 这一段用，已接着从头循环；听一下接头")
        fade_filter = ""
        if j + 1 < len(sections):
            fade_filter = f"afade=t=out:st={max(0, length - 0.35):.3f}:d={min(length, 0.35):.3f},"
        chains.append(f"[{idx}:a]atrim=start={sec.get('offset', 0)}:duration={length:.3f},asetpts=PTS-STARTPTS,"
                      f"aresample={SAMPLE_RATE},aformat=sample_fmts=fltp:channel_layouts=stereo,"
                      f"volume={BGM_GAIN_DB + sec.get('gain_db', 0):.1f}dB,afade=t=in:d=0.25,"
                      f"{fade_filter}"
                      f"adelay={int(start * 1000)}:all=1[m{j}]")
        music.append(f"[m{j}]")
    if music:
        chains.append(f"anullsrc=r={SAMPLE_RATE}:cl=stereo,atrim=duration={total:.4f}[mbase]")
        chains.append(f"[mbase]{''.join(music)}amix=inputs={len(music) + 1}:normalize=0:duration=first[bgm]")
        chains.append("[bgm][key]sidechaincompress=threshold=0.03:ratio=4:attack=15:release=300[duck]")
        chains.append("[dlg][duck]amix=inputs=2:normalize=0:duration=first[mix]")
    else:
        chains.append("[key]anullsink")
        chains.append("[dlg]anull[mix]")
    # Level short peaks before measuring the mix. Compensate the limiter's lookahead to keep lip sync.
    chains.append("[mix]alimiter=limit=0.25:attack=4:release=25:level=0:latency=1[master]")
    raw = p.path("final", "mix_raw.wav")
    media.run([media.FFMPEG, "-v", "error", "-y", *inputs, "-filter_complex", ";".join(chains), "-map", "[master]",
               "-t", f"{total:.4f}", "-c:a", "pcm_s16le", raw])
    m = loudness(raw)
    out = p.path("final", "mix.wav")
    if m["input_i"] in ("-inf", "inf"):
        # An intentionally silent timeline has no measurable loudness.
        shutil.copyfile(raw, out)
        return out
    media.run([media.FFMPEG, "-v", "error", "-y", "-i", raw, "-af",
               f"loudnorm=I={TARGET_LUFS}:TP={TARGET_TP}:LRA=11:measured_I={m['input_i']}:measured_TP={m['input_tp']}:"
               f"measured_LRA={m['input_lra']}:measured_thresh={m['input_thresh']}:offset={m['target_offset']}:linear=true,"
               f"aresample={SAMPLE_RATE}", "-c:a", "pcm_s16le", out])
    return out


def upscaled(p: Project, r: dict) -> tuple[Path, float]:
    """The row's frames (with SR_HANDLE either side) upscaled 2x, and the source time the segment starts at."""
    clip = p.path(r["clip"])
    rate = (r.get("motion") or media.motion_stats(clip))["fps"]
    start = max(0, math.floor((r["in"] - SR_HANDLE) * rate + 1e-6))
    end = math.ceil((r["out"] + SR_HANDLE) * rate - 1e-6) + 4          # the render reads 3 frames past the out-point
    path, first = upscale.segment(clip, p.path("clips", "x2", f"{r['id']}.mp4"), start, end)
    return path, first / rate


def _upscale_rows(p: Project, rows: list[dict]) -> list[tuple[Path, float]]:
    with upscale.gpu():
        return [upscaled(p, r) for r in rows]


# ---------------------------------------------------------------- cover

def cover_frame(s: dict, edl: dict) -> tuple[dict, float]:
    """The cut's row and source second the cover is taken from: the script's cover.shot (and cover.at, seconds into
    that shot's clip), else the middle of the shot with the most people in it (the first such shot)."""
    c = s.get("cover") or {}
    rows = edl["shots"]
    mine = [r for r in rows if r["id"].split(".")[0] == c.get("shot")]
    if mine:          # the jump-cut piece holding cover.at, else the nearest one
        row = min(mine, key=lambda r: 0.0 if "at" not in c or r["in"] <= c["at"] <= r["out"]
                  else min(abs(c["at"] - r["in"]), abs(c["at"] - r["out"])))
    else:
        people = {x["id"]: len(set(x.get("cast", []))) for x in s["shots"]}
        row = max(rows, key=lambda r: (people.get(r["id"].split(".")[0], 0), -rows.index(r)))
    at = c["at"] if "at" in c and row["id"].split(".")[0] == c.get("shot") else (row["in"] + row["out"]) / 2
    return row, min(max(float(at), row["in"]), row["out"] - 1 / FPS)


def make_cover(p: Project, source: Path, t: float) -> Path:
    """final/cover.jpg: the frame at `t` seconds of `source` (a clip or its 2x segment) at the delivery size, with
    the script's cover title (and subtitle) drawn on in the sample's heavy, outlined game-ad style."""
    from PIL import Image, ImageDraw, ImageFilter, ImageFont
    w, h = p.size
    c = p.script().get("cover") or {}
    still = p.path("final", "cover_frame.png")
    media.run([media.FFMPEG, "-v", "error", "-y", "-ss", f"{max(0.0, t):.3f}", "-i", source, "-frames:v", "1",
               "-vf", f"scale={w}:{h}:force_original_aspect_ratio=increase:flags=lanczos,crop={w}:{h}", "-update", "1",
               still])
    with Image.open(still) as im:
        img = im.convert("RGB")
    vertical = h > w
    size = int((w * 0.13) if vertical else (h * 0.15))
    shade = Image.new("L", (1, h))
    for y in range(h):                          # darken the top so the title reads on any frame
        shade.putpixel((0, y), int(150 * max(0.0, 1 - y / (h * 0.42))))
    img = Image.composite(Image.new("RGB", (w, h), "black"), img, shade.resize((w, h)))
    draw = ImageDraw.Draw(img)

    def lines_of(text: str, font) -> list[str]:
        out = []
        for part in text.split("\n"):
            line = ""
            for ch in part:
                if line and font.getlength(line + ch) > w * 0.9:
                    out.append(line)
                    line = ""
                line += ch
            out.append(line)
        return out

    y = h * (0.09 if vertical else 0.06)
    for text, scale, fill in ((c.get("title", ""), 1.0, "#ffd23f"), (c.get("subtitle", ""), 0.45, "#ffffff")):
        if not text:
            continue
        font = ImageFont.truetype(str(FONT_DIR / "SourceHanSansSC-Heavy.otf"), max(24, int(size * scale)))
        while max(font.getlength(x) for x in lines_of(text, font)) > w * 0.9 and font.size > 24:
            font = ImageFont.truetype(str(FONT_DIR / "SourceHanSansSC-Heavy.otf"), font.size - 4)
        for line in lines_of(text, font):
            x = (w - font.getlength(line)) / 2
            stroke = max(3, int(font.size * 0.09))
            shadow = Image.new("L", (w, h), 0)
            ImageDraw.Draw(shadow).text((x + stroke, y + stroke * 1.4), line, font=font, fill=200,
                                        stroke_width=stroke, stroke_fill=200)
            img = Image.composite(Image.new("RGB", (w, h), "black"), img, shadow.filter(ImageFilter.GaussianBlur(stroke)))
            draw = ImageDraw.Draw(img)
            draw.text((x, y), line, font=font, fill=fill, stroke_width=stroke, stroke_fill="#1a1206")
            y += font.size * 1.18
        y += size * 0.12
    dst = p.path("final", "cover.jpg")
    img.save(dst, quality=94)
    return dst


def cover(p: Project) -> Path:
    """A preview of the cover from the current cut: the 2x segment when it is already upscaled from the current
    clip, else the clip. Without edl.json the cut is planned in memory (nothing is written)."""
    if not p.script().get("cover"):
        raise ValueError("script.json has no cover (title, optional subtitle, shot, at)")
    edl = read(p.path("edl.json")) if p.path("edl.json").exists() else build_edl(p, save=False)
    if stale_reasons(p, edl):
        edl = build_edl(p, save=False)
    row, at = cover_frame(p.script(), edl)
    clip = p.path(row["clip"])
    segment = p.path("clips", "x2", f"{row['id']}.mp4")
    rate = (row.get("motion") or media.motion_stats(clip))["fps"]
    start = upscale.cached(clip, segment, round(at * rate), round(at * rate) + 1)
    if start is not None:
        return make_cover(p, segment, at - start / rate)
    return make_cover(p, clip, at)


def render(p: Project) -> Path:
    edl = read(p.path("edl.json"))
    reasons = stale_reasons(p, edl)
    if reasons:
        raise ValueError(f"edl.json is out of date ({'; '.join(reasons)}): run final --rebuild")
    w, h = p.size
    aspect = p.brief["aspect"]
    p.path("final").mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(max_workers=1) as pool:      # the GPU upscales while the sound is mixed
        pictures = pool.submit(lambda: _upscale_rows(p, edl["shots"]))
        ass, _ = write_subs(p, edl)
        mix = render_audio(p, edl)
        sources = pictures.result()
    head = bool(edl.get("cover_frame"))
    if head:
        row, at = cover_frame(p.script(), edl)
        source, offset = sources[edl["shots"].index(row)]
        cover_jpg = make_cover(p, source, at - offset)
    inputs, chains, labels = [], [], []
    n_in = lambda: sum(1 for x in inputs if x == "-i")
    if head:
        inputs += ["-loop", "1", "-framerate", str(FPS), "-t", f"{1 / FPS:.4f}", "-i", str(cover_jpg)]
        cover_fit = (f"scale={w}:{h}:force_original_aspect_ratio=increase:flags=lanczos:in_range=pc:out_range=tv:"
                     f"in_color_matrix=bt601:out_color_matrix=bt709,crop={w}:{h},setsar=1,format=yuv420p")
        chains.append(f"[0:v]{cover_fit},fps={FPS},trim=end_frame=1,setpts=PTS-STARTPTS,setparams=range=tv[vh]")
        labels.append("[vh]")
    for i, (r, (source, offset)) in enumerate(zip(edl["shots"], sources)):
        inputs += ["-i", str(source)]
        idx = n_in() - 1
        speed = r.get("speed", 1.0)
        clip = p.path(r["clip"])
        a, b = r["in"] - offset, r["out"] - offset         # times in the upscaled segment
        # a clip padded with repeated frames (e.g. every 4th frame a copy) loses the copies first,
        # so the blend below spreads the real frames evenly instead of stuttering on each copy
        motion = r.get("motion") or media.motion_stats(clip)
        dedup = "mpdecimate=max=1," if motion["dedup"] else ""
        rate = motion["fps"]
        if abs(speed - 1.0) < 1e-3 and abs(rate - FPS) < 0.01 and not dedup:     # source frames as they are
            cut = f"trim=start_frame={round(a * FPS)}:end_frame={round(a * FPS) + frames(r)},setpts=PTS-STARTPTS"
        else:
            # a sped-up shot (or a clip at another rate) is retimed by blending (framerate), never by fps=,
            # which repeats or drops whole frames; take 3 extra source frames so the exact frame count below
            # never needs a cloned (frozen) frame. Trimmed by frame index: a rounded start time can fall just past
            # the in-frame and open a frame late, off the sound
            cut = (f"trim=start_frame={round(a * rate)}:end_frame={round(b * rate) + 3},{dedup}"
                   f"setpts=(PTS-STARTPTS)/{speed:.4f},framerate=fps={FPS}:interp_start=32:interp_end=224")
        chains.append(f"[{idx}:v]{cut},setsar=1,format=yuv420p,tpad=stop_mode=clone:stop=2,trim=end_frame={frames(r)},"
                      f"setpts=PTS-STARTPTS,setparams=range=tv[v{i}]")
        labels.append(f"[v{i}]")
    inputs += ["-i", str(WARNING[aspect])]
    warn_idx = n_in() - 1
    inputs += ["-i", str(mix)]
    mix_idx = n_in() - 1
    fonts = FONT_DIR.as_posix().replace(":", "\\:")
    subs = ass.relative_to(p.dir).as_posix()
    chains.append(f"{''.join(labels)}concat=n={len(labels)}:v=1:a=0,subtitles={subs}:fontsdir='{fonts}'[vs]")
    chains.append(f"[{warn_idx}:v]scale={w}:{h}:flags=lanczos,format=rgba[warn]")
    chains.append("[vs][warn]overlay=0:0:format=auto,format=yuv420p,"
                  "setparams=range=tv:colorspace=bt709:color_primaries=bt709:color_trc=bt709[vout]")
    name = f"{p.name}_{aspect.replace(':', 'x')}.mp4"
    dst = p.path("final", name)
    tmp = dst.with_suffix(".render.mp4")
    args = [media.FFMPEG, "-v", "error", "-y", "-abort_on", "empty_output_stream", *inputs]
    maps = ["-map", "[vout]", "-map", f"{mix_idx}:a"]
    if head:
        args += ["-i", str(cover_jpg)]
        maps += ["-map", f"{mix_idx + 1}:v", "-c:v:1", "mjpeg", "-disposition:v:1", "attached_pic"]
    args += ["-filter_complex", ";".join(chains), *maps,
             "-c:v:0", "libx264", "-preset", X264_PRESET, "-crf", "22", "-profile:v:0", "high", "-pix_fmt:v:0", "yuv420p",
             "-color_range:v:0", "tv", "-colorspace:v:0", "bt709", "-color_primaries:v:0", "bt709", "-color_trc:v:0", "bt709",
             "-r:v:0", str(FPS), "-c:a", "aac", "-b:a", "192k", "-ar", str(SAMPLE_RATE), "-movflags", "+faststart",
             "-metadata", f"title={p.script().get('title', p.name)}", tmp]
    media.run(args, cwd=p.dir)
    tmp.replace(dst)
    write(p.path("final", "edl.json"), edl)        # what this MP4 was cut from, for its review (see exported)
    shutil.copy2(dst, p.dir.parent / dst.name)     # a copy of the deliverable sits directly in the work folder
    return dst


def exported(p: Project) -> dict:
    """The EDL the exported MP4 was cut from: final/edl.json when present, else edl.json. edl.json may already be
    ahead of the MP4 (`edl` was run since)."""
    copy = p.path("final", "edl.json")
    return read(copy) if copy.exists() else read(p.path("edl.json"))


CHECK_TOP = 0.6        # check_cuts measures the top of the frame, above the subtitles and the warning overlay
HELD_DIFF = 0.1        # ... where a held (repeated) frame measures at most ~0.05 and calm real motion 0.12-0.45
HELD_FULL = 0.06       # ... and at most this over the whole frame: people moving low in a wide shot are not a held frame


def check_cuts(p: Project, path: Path | None = None, edl: dict | None = None) -> list[str]:
    """Black frames around a cut, and still (repeated) frames in the last 4 frames before one: the stutter viewers
    notice right before a cut. And hard cuts that are not edit points: a few frames of another composition inside
    a shot read as a jump. Measured above the subtitles and the warning overlay (burned into every frame)."""
    edl = edl or exported(p)
    path = path or p.path("final", f"{p.name}_{p.brief['aspect'].replace(':', 'x')}.mp4")
    with ThreadPoolExecutor(max_workers=2) as pool:
        whole = pool.submit(media.signal, path)
        diffs, levels, spreads = media.signal(path, spread=True, crop=CHECK_TOP)
        full = whole.result()[0]
    t, problems = (1 / FPS if edl.get("cover_frame") else 0.0), []
    bounds = [round(t * FPS)]
    for r in edl["shots"]:
        a = bounds[-1]
        start = t
        bounds.append(round((t := t + span(r)) * FPS))
        k = bounds[-1]
        # each shot's own first and last 4 frames, so black at a shot's head is never blamed on the shot before it
        end = "end of the film" if r is edl["shots"][-1] else "cut"
        for frames, where, at in ((range(a, min(a + 4, k, len(levels))), "start of the shot", start),
                                  (range(max(a + 4, k - 4), min(k, len(levels))), end, t)):
            if [i for i in frames if media.blank(levels[i], spreads[i])]:
                problems.append(f"{r['id']}: black frames at the {where} at {at:.2f}s (a dip to black, not a hard cut)")
        if r is edl["shots"][-1]:
            break
        tail = diffs[max(0, k - 4):k]
        if any(x < HELD_DIFF and y < HELD_FULL for x, y in zip(tail, full[max(0, k - 4):k])):
            problems.append(f"{r['id']}: still frame before the cut at {t:.2f}s (diffs {[round(x, 2) for x in tail]})")
    if abs(len(levels) - bounds[-1]) > 1:           # every boundary below would be off
        return [f"{path.name} has {len(levels)} frames, the EDL {bounds[-1]}: not the cut this EDL describes -- "
                f"export it again (final)"]
    for i in media.cut_peaks(diffs):
        k = next((k for k in range(1, len(bounds)) if i < bounds[k]), None)
        if k is not None and all(abs(i - b) > 1 for b in bounds):
            problems.append(f"{edl['shots'][k - 1]['id']}: hard cut inside the shot at {i / FPS:.2f}s -- a few frames of "
                            f"another composition read as a jump; trim the shot to one side of it")
    return problems


def check_speech_cuts(p: Project, edl: dict | None = None) -> list[str]:
    """Dialogue clipped at a cut: voice still going at a shot's out-point (or already going at its in-point), and voice
    that runs to the very end of the generated clip (the generation itself cut the word: regenerate with +1 s)."""
    edl = edl or read(p.path("edl.json"))
    problems, decoded = [], {}
    for r in edl["shots"]:
        if not r.get("voice") and not r.get("subs"):
            continue
        clip = p.path(r["clip"])
        if clip not in decoded:                     # jump-cut pieces share a clip
            qa = read(clip.with_suffix(".qa.json"), {})
            decoded[clip] = dialogue.levels_for(p, clip, qa), media.duration(clip)
        levels, dur = decoded[clip]
        if not levels:
            problems.append(f"{r['id']}: no audible track for the dialogue")
            continue
        if r["out"] < dur - 0.02 and media.voiced(levels, r["out"] - 0.04, min(dur, r["out"] + 0.2)):
            # how far the voice goes on past the cut, against what the L-cut tail still lets through
            stops = media.speech_bounds(levels, r["out"] - 0.04, r["out"])[1]
            tail = 0.0 if r is edl["shots"][-1] else AUDIO_TAIL
            heard = min(r.get("audio_end", dur), r["out"] + tail * r.get("speed", 1.0))
            if stops >= dur - 0.06:
                pass                    # the voice runs to the clip's end: reported below
            elif stops > heard:
                problems.append(f"{r['id']}: voice still going at the out-point ({r['out']:.2f}s of {dur:.2f}s, voice to "
                                f"{stops:.2f}s) -- check the end of the line")
            elif stops > r["out"] + 0.05 and r["out"] < dur - 0.1:
                problems.append(f"{r['id']}: the picture cuts at {r['out']:.2f}s while the voice runs to {stops:.2f}s -- "
                                f"move the out-point after the voice (cut only where nobody speaks)")
        # Also near the clip start, where a voice that opens before the default 0.25 s in-point loses its first
        # consonant. There the window is narrow and the line must start right there, because a clip
        # may open on a short burst of noise that is not the line.
        near = r["in"] <= 0.3
        line_here = not near or (r.get("voice") or [99])[0] <= r["in"] + 0.15
        if r["in"] > 0.05 and line_here and media.voiced(levels, r["in"] - (0.08 if near else 0.2),
                                                         r["in"] + (0.04 if near else 0.02)):
            problems.append(f"{r['id']}: voice already going at the in-point ({r['in']:.2f}s) -- check the first word")
        voice = r.get("voice") or [0, 0]
        if voice[1] >= dur - 0.06 and media.voiced(levels, dur - 0.15, dur):
            problems.append(f"{r['id']}: voice runs to the end of the clip ({dur:.2f}s) -- check the last word; "
                            f"regenerate with gen_seconds +1 (in a clip group: give the shot a longer `window`) if it is cut")
    return problems
