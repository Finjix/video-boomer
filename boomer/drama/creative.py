"""The script's mechanical checks, and the material the main agent writes the creative stages from.

The main agent does every creative stage itself: it watches the sample (frame sheets), looks at the asset images,
writes analysis/*.json, concepts.md and script.json by docs/drama-script-spec.md, and re-frames aspect variants.
Gemini only transcribes audio (here the sample's dialogue; the clips and the final cut in render and review).
"""
from __future__ import annotations

import re
from pathlib import Path

from boomer import gemini
from boomer.drama import media
from boomer.drama.project import Project, read, write

GAME_NAME = "无尽冬日"     # every cut says the game name at least once, in any line


def chars(line: str) -> int:
    """Spoken characters of a line (punctuation and spaces do not count)."""
    return len(re.sub(r"[\s，。！？、；：,.!?;:~…“”\"'《》（）()【】-]", "", line))


# ---------------------------------------------------------------- analysis material

SAMPLE_ASR = """这是一条《无尽冬日》（冰雪末日生存游戏）买量短剧视频的音频。逐句转写听到的中文台词，给出每句开始/结束秒数（精确到 0.1 秒）
和说话人的声音（如：中年男声、年轻女声），以及每段 BGM 和明显音效出现的时间。只写真的听到的内容，听不清的字用 ? 代替。
只输出 JSON：{"lines":[{"start":0,"end":0,"voice":"","text":""}],"music":[{"start":0,"end":0,"what":""}],
"sfx":[{"time":0,"what":""}]}"""


def prepare_analysis(p: Project) -> dict:
    """What the main agent needs to write analysis/sample.json and analysis/assets.json itself: the sample video as
    2 fps frame sheets (analysis/sample_sheets/, 12 frames = 6 s each, every frame labelled with its time), a Gemini
    transcript of its audio (analysis/sample_transcript.json), and the asset images to look at."""
    out = {"assets": [a["path"] for a in p.assets()]}
    video = p.brief.get("sample_video")
    if not video:
        return out
    frames, folder = p.path("analysis", "sample_frames"), p.path("analysis", "sample_sheets")
    for d in (frames, folder):
        d.mkdir(parents=True, exist_ok=True)
        for old in d.glob("*.jpg"):
            old.unlink()
    media.run([media.FFMPEG, "-v", "error", "-y", "-i", video, "-map", "0:v:0", "-vf", "fps=2,scale=480:-2",
               "-q:v", "3", frames / "f_%04d.jpg"])
    shots = sorted(frames.glob("f_*.jpg"))
    out["sample_sheets"] = [str(media.image_grid(shots[n:n + 12], folder / f"sample_{n // 12 + 1:02d}.jpg", columns=4,
                                                 width=480, labels=[f"{(n + i) / 2:.1f}s" for i in range(len(shots[n:n + 12]))]))
                            for n in range(0, len(shots), 12)]
    audio = media.audio_proxy(Path(video), p.path("analysis", "sample_audio.mp3"))
    try:
        write(p.path("analysis", "sample_transcript.json"), gemini.generate([SAMPLE_ASR, audio], json_out=True))
        out["sample_transcript"] = str(p.path("analysis", "sample_transcript.json"))
    except Exception as error:            # the sheets are still usable; rerun analyze for the transcript
        out["sample_transcript_error"] = str(error)[:300]
    return out


# ---------------------------------------------------------------- checks

def check(p: Project) -> list[str]:
    """Mechanical checks the reviewer should not have to do by eye."""
    s, problems = p.script(), []
    asset_ids = {a["id"] for a in p.assets()}
    cast = {c["id"]: c for c in s.get("cast", [])}
    locations = {l["id"] for l in s.get("locations", [])}
    for c in cast.values():
        if c.get("asset") not in asset_ids:
            problems.append(f"cast {c['id']}: asset {c.get('asset')!r} not in the brief")
    total = 0.0
    ids = set()
    for shot in s.get("shots", []):
        sid = shot.get("id")
        if sid in ids:
            problems.append(f"{sid}: duplicate shot id")
        ids.add(sid)
        total += float(shot.get("seconds", 0))
        if shot.get("location") not in locations:
            problems.append(f"{sid}: unknown location {shot.get('location')}")
        for who in shot.get("cast", []):
            if who not in cast:
                problems.append(f"{sid}: unknown cast {who}")
        if sum(chars(d.get("line", "")) for d in shot.get("dialogue", [])) > 24:
            problems.append(f"{sid}: more than 24 chars of lines in one shot")
        for d in shot.get("dialogue", []):
            if chars(d.get("line", "")) > 15:
                problems.append(f"{sid}: line longer than 15 chars: {d['line']}")
        if not 4 <= int(shot.get("gen_seconds", 5)) <= 12:
            problems.append(f"{sid}: gen_seconds {shot.get('gen_seconds')} outside 4-12")
        if shot.get("mode", "frames") not in ("frames", "reference"):
            problems.append(f"{sid}: unknown mode {shot.get('mode')}")
        elif shot.get("mode") == "reference":
            problems.append(f"{sid}: mode reference takes it out of its clip group (generated alone from the character "
                            f"sheets; costumes drift) -- keep it only if first-frame mode kept failing for this shot")
    limit = p.brief["max_seconds"]          # the script may use the whole limit: the cut plays at 1.2x
    if total > limit:
        problems.append(f"total {total:.1f}s exceeds {limit}s")
    shots = s.get("shots", [])
    silent = [x["id"] for x in shots if not x.get("dialogue")]
    if len(silent) > 2:
        problems.append(f"{len(silent)} shots without lines ({', '.join(silent)}); at most 2")
    for x in shots:
        if not x.get("dialogue") and float(x.get("seconds", 0)) > 2.2:
            problems.append(f"{x['id']}: silent shot of {x['seconds']}s; keep it under 2.2s")
        n = sum(chars(d.get("line", "")) for d in x.get("dialogue", []))
        if n and n / float(x.get("seconds", 1) or 1) < 3.0:
            problems.append(f"{x['id']}: {n} chars over {x.get('seconds')}s plans slow speech; shorten the shot")
        if len(x.get("dialogue", [])) > 1 and len(set(x.get("cast", []))) < 2:
            problems.append(f"{x['id']}: several lines but only one person in frame")
    problems += camera_problems(shots)
    problems += staging_problems(s)
    problems += quote_problems(shots)
    from boomer.drama import render          # render imports this module
    problems += render.group_problems(s)
    group = [x for x in shots if len(set(x.get("cast", []))) >= 2]
    if shots and len(group) < 0.4 * len(shots):
        problems.append(f"only {len(group)}/{len(shots)} shots have two or more characters in frame; want 40%+")
    if shots and not any(GAME_NAME in d.get("line", "") for x in shots for d in x.get("dialogue", [])):
        problems.append(f"no line says the game name 「{GAME_NAME}」; work it into one line")
    banned = ("最强", "第一", "顶级", "最好")
    for shot in s.get("shots", []):
        for d in shot.get("dialogue", []):
            if any(w in d.get("line", "") for w in banned):
                problems.append(f"{shot['id']}: absolute wording in line {d['line']}")
    problems += variant_problems(p)
    return problems


def variant_problems(p: Project) -> list[str]:
    """An aspect variant (`variant` command) keeps the source film's story: same shots, places, cast, lines and
    timing. Only the framing fields (keyframe_prompt, video_prompt, blocking, camera...) may change."""
    source = p.path("source_script.json")
    if not p.brief.get("variant_of") or not source.exists():
        return []
    def story(x: dict) -> tuple:
        return (x.get("id"), x.get("location"), tuple(x.get("cast", [])), float(x.get("seconds", 0)),
                tuple((d.get("who"), d.get("line")) for d in x.get("dialogue", [])))
    old, new = [story(x) for x in read(source)["shots"]], [story(x) for x in p.script()["shots"]]
    if [x[0] for x in old] != [x[0] for x in new]:
        return [f"variant of {p.brief['variant_of']}: shots differ from the source ({[x[0] for x in old]})"]
    return [f"{a[0]}: variant changed the story (location/cast/seconds/lines); source has {a[1:]}"
            for a, b in zip(old, new) if a != b]


QUOTED = re.compile(r"[“「‘\"]([^”」’\"]{2,40})[”」’\"]")
SCREEN_WORDS = ("显示", "写着", "屏幕", "面板", "字样", "标着", "牌", "字幕", "弹出", "数字")


def spoken(text: str) -> str:
    return re.sub(r"[\s，。！？、；：,.!?;:~…“”\"'‘’《》（）()【】「」-]", "", text)


def quote_problems(shots: list[dict]) -> list[str]:
    """The Magi prompt carries the lines only inside video_prompt (and acting), so every line must be quoted there word
    for word, and nothing else may be quoted as speech: an old line left in after an edit gets spoken (S08 kept
    saying 365). Quotes right after screen words (显示/面板/牌...) are screen text and pass."""
    problems = []
    for x in shots:
        lines = [spoken(d.get("line", "")) for d in x.get("dialogue", []) if spoken(d.get("line", ""))]
        prompt = spoken(x.get("video_prompt", ""))
        for d in x.get("dialogue", []):
            if spoken(d.get("line", "")) and spoken(d["line"]) not in prompt:
                problems.append(f"{x['id']}: video_prompt does not quote the line “{d['line']}” word for word "
                                f"(Magi only speaks what the prompt says)")
        for field in ("video_prompt", "acting"):
            text = x.get(field, "")
            for m in QUOTED.finditer(text):
                said = spoken(m.group(1))
                if not said or any(said in line for line in lines) or any(w in text[max(0, m.start() - 8):m.start()]
                                                                         for w in SCREEN_WORDS):
                    continue
                problems.append(f"{x['id']}: {field} quotes “{m.group(1)}”, which is not in its dialogue -- an old "
                                f"line? Magi speaks quoted lines (ignore if it is screen text)")
    return problems


SIZES = ("大远景", "中全景", "中近景", "大特写", "远景", "全景", "中景", "近景", "特写")
MOVES = {"推": "推", "拉": "拉", "摇": "摇", "移": "移", "跟": "跟", "升": "升", "降": "升", "手持": "手持", "环绕": "环绕", "甩": "摇"}


def shot_size(shot: dict) -> str:
    text = shot.get("shot", "")
    return next((k for k in SIZES if k in text), "?")


def camera_moves(shot: dict) -> set:
    text = shot.get("camera", "")
    return {v for k, v in MOVES.items() if k in text}


def camera_problems(shots: list[dict]) -> list[str]:
    """Shot-size variety, no two neighbours alike, over-the-shoulder coverage and camera-move variety."""
    problems = []
    sizes = [shot_size(x) for x in shots]
    if len(set(sizes) - {"?"}) < 4:
        problems.append(f"only {len(set(sizes) - {'?'})} shot sizes used ({', '.join(sorted(set(sizes)))}); want 4+")
    for a, b, sa, sb in zip(shots, shots[1:], sizes, sizes[1:]):
        ots_a, ots_b = "过肩" in a.get("shot", ""), "过肩" in b.get("shot", "")
        # an OTS pair (shot/reverse) is two angles even at one size
        if sa == sb and not ots_a and not ots_b and camera_moves(a) == camera_moves(b):
            problems.append(f"{a['id']}→{b['id']}: same size ({sa}) and same camera; change size or angle")
    two_talk = [x for x in shots if len({d.get("who") for d in x.get("dialogue", [])}) > 1
                or len(set(x.get("cast", []))) >= 2 and x.get("dialogue")]
    ots = [x for x in shots if "过肩" in x.get("shot", "")]
    if two_talk and len(ots) < 2:
        problems.append(f"{len(ots)} over-the-shoulder shots; want at least one shot/reverse pair (2)")
    moves = set().union(*[camera_moves(x) for x in shots]) if shots else set()
    if len(moves) < 4:
        problems.append(f"camera moves used: {', '.join(sorted(moves)) or 'none'}; want 4+ kinds")
    static = [x["id"] for x in shots if not camera_moves(x)]
    if len(static) > 3:
        problems.append(f"{len(static)} shots without a camera move ({', '.join(static)}); at most 3")
    return problems


def staging_problems(s: dict) -> list[str]:
    """Blocking for every location with group shots, an end state per shot, and length caps on the widest and closest sizes."""
    problems, shots = [], s.get("shots", [])
    group_locs = {x.get("location") for x in shots if len(set(x.get("cast", []))) >= 2}
    for loc in s.get("locations", []):
        if loc.get("id") in group_locs and not loc.get("blocking"):
            problems.append(f"location {loc['id']}: group shots but no blocking (who stands where, facing whom)")
    missing = [x.get("id") for x in shots if not x.get("end_state")]
    if missing:
        problems.append(f"{len(missing)} shots without end_state ({', '.join(missing)})")
    problems += background_problems(s)
    for x in shots:
        size, sec = shot_size(x), float(x.get("seconds", 0))
        if size == "大特写" and sec > 1.5:
            problems.append(f"{x['id']}: 大特写 for {sec}s; keep it to 1.5s")
        if size in ("大远景", "远景", "全景") and not x.get("dialogue") and sec > 2:
            problems.append(f"{x['id']}: silent {size} for {sec}s; a space-setting wide shot is 2s at most")
    return problems


def background_problems(s: dict) -> list[str]:
    """Every location says what keeps moving behind the action, every shot what moves behind it: Magi animates a
    still first frame and leaves unnamed background elements frozen."""
    problems, shots = [], s.get("shots", [])
    used = {x.get("location") for x in shots}
    for loc in s.get("locations", []):
        if loc.get("id") in used and not loc.get("background_motion"):
            problems.append(f"location {loc['id']}: no background_motion (what keeps moving behind the action)")
    missing = [x.get("id") for x in shots if not x.get("background")]
    if missing:
        problems.append(f"{len(missing)} shots without background ({', '.join(missing)})")
    return problems


def script_markdown(s: dict) -> str:
    """Readable table of the script for review."""
    rows = [f"# {s.get('title')}（{s.get('total_seconds')}s）", s.get("logline", ""), "",
            "| 镜 | 秒 | 节拍 | 景别/运镜 | 画面 | 台词 | 生成 | 配乐 |", "|---|---|---|---|---|---|---|---|"]
    for sh in s.get("shots", []):
        lines = " / ".join(f"{d.get('who')}：{d.get('line')}" for d in sh.get("dialogue", []))
        rows.append(f"| {sh.get('id')} | {sh.get('seconds')} | {sh.get('beat')} | {sh.get('shot')}/{sh.get('camera')} | "
                    f"{sh.get('video_prompt', '').replace('|', '/')} | {lines} | {sh.get('mode', 'frames')} {sh.get('gen_seconds')}s | {sh.get('music')} |")
    c = s.get("cover", {})
    rows += ["", f"**封面**：{c.get('title')} / {c.get('subtitle')}", "", f"**自检**：{s.get('review_notes')}"]
    return "\n".join(rows)
