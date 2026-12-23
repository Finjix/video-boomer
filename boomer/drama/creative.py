"""Prepare the sample, check render inputs and give the editor a readable shot list."""
from __future__ import annotations

import math
import re
from pathlib import Path

from boomer.drama import media
from boomer.drama.project import Project, read

def spoken(text: str) -> str:
    return re.sub(r"[\W_]+", "", text)


def chars(line: str) -> int:
    return len(spoken(line))


def off_screen(shot: dict, line: dict) -> bool:
    """A line said by a character the shot's `cast` leaves out (no `cast`: nobody in frame, as everywhere else):
    heard, not seen."""
    return line.get("who") not in (None, "extra") and line.get("who") not in (shot.get("cast") or [])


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


# Script fields the pipeline reads; anything else is a typo.
FIELDS = {
    "script": {"title", "style", "cast", "locations", "props", "shots", "clip_groups", "cover", "story", "logline", "must_know",
               "terms", "review_notes"},
    "cast": {"id", "asset", "name", "look_zh", "voice"},
    "prop": {"id", "name", "look_zh", "size", "asset"},
    "location": {"id", "place", "blocking", "stage", "background_motion"},
    "shot": {"id", "seconds", "location", "cast", "shot", "camera", "video_prompt", "dialogue", "must_show", "acting",
             "end_state", "changes", "stage", "background", "music", "window", "gen_seconds", "solo", "continue_from",
             "beat", "logic", "keyframe_prompt", "props"},
    "dialogue": {"who", "speaker", "line", "emotion", "at"},
    "cover": {"title", "subtitle", "shot", "at"},
}
# Fields of older workflows: an old script says to delete them (the drawn reference images are worked out from the
# locations' place, blocking and stage, the shots' changes and keyframe_prompt).
RETIRED = {"look_en", "plate_prompt", "prompt", "mode", "stills"}


def _fields(kind: str, where: str, value) -> list[str]:
    if not isinstance(value, dict):
        return [f"{where}: must be an object"]
    return [f"{where}: unknown field {key!r}" + (" (no longer used, delete it: the plates, masters and keyframes are "
                                                 "drawn from place, blocking, stage, changes and keyframe_prompt)"
                                                 if key in RETIRED else "")
            for key in sorted(set(value) - FIELDS[kind])]


def _label(kind: str, value) -> str:
    return f"{kind} {value.get('id') if isinstance(value, dict) else repr(value)}"


# Fields read as text; a number, list or null there is an input error.
TEXT = {"script": ("title", "style", "logline", "review_notes"), "cast": ("asset", "name", "look_zh", "voice"),
        "location": ("place", "blocking", "background_motion"), "prop": ("name", "look_zh", "size", "asset"),
        "shot": ("location", "shot", "camera", "video_prompt", "must_show", "acting", "end_state", "changes",
                 "background", "logic", "music", "keyframe_prompt"),
        "dialogue": ("speaker", "emotion"), "cover": ("title", "subtitle")}


def _ids_list(value) -> bool:
    return isinstance(value, list) and all(isinstance(i, str) for i in value)


def _types(s: dict) -> list[str]:
    """Values of the wrong type, for a script whose entries are objects with ids: the later checks read them as
    text and id lists."""
    errors = [f"script: {key} must be text" for key in TEXT["script"] if key in s and not isinstance(s[key], str)]
    groups = s.get("clip_groups")
    if groups is not None and not (isinstance(groups, list) and all(
            _ids_list(g) or isinstance(g, dict) and _ids_list(g.get("shots", [])) for g in groups)):
        errors.append('clip_groups: each group is a list of shot ids or {"shots": [shot ids]}')
    for c in s.get("cast", []):
        errors += [f"cast {c['id']}: {key} must be text" for key in TEXT["cast"] if key in c and not isinstance(c[key], str)]
    for loc in s.get("locations", []):
        errors += [f"location {loc['id']}: {key} must be text" for key in TEXT["location"]
                   if key in loc and not isinstance(loc[key], str)]
    for x in s.get("props", []):
        errors += [f"prop {x['id']}: {key} must be text" for key in TEXT["prop"] if key in x and not isinstance(x[key], str)]
    cover = s.get("cover")
    if isinstance(cover, dict):
        errors += [f"cover: {key} must be text" for key in TEXT["cover"] if key in cover and not isinstance(cover[key], str)]
    for x in s["shots"]:
        sid = x["id"]
        errors += [f"{sid}: {key} must be text" for key in TEXT["shot"] if key in x and not isinstance(x[key], str)]
        if "cast" in x and not _ids_list(x["cast"]):
            errors.append(f"{sid}: cast must be a list of cast ids")
        if "props" in x and not _ids_list(x["props"]):
            errors.append(f"{sid}: props must be a list of prop ids")
        if "continue_from" in x and not (isinstance(x["continue_from"], str) or _ids_list(x["continue_from"])):
            errors.append(f"{sid}: continue_from must be a shot id or a list of shot ids")
        if any(not isinstance(d.get("line"), str) for d in x.get("dialogue", [])):
            errors.append(f"{sid} dialogue: line must be text")
        if any(key in d and not isinstance(d[key], str) for d in x.get("dialogue", []) for key in TEXT["dialogue"]):
            errors.append(f"{sid} dialogue: speaker and emotion must be text")
    return errors


def check(p: Project) -> list[str]:
    """Only concrete input errors. Creative choices and timing targets are reviewed separately."""
    from boomer.drama import render, stage, stills
    s, errors = p.script(), []
    errors += _fields("script", "script", s)
    if errors:
        return errors
    for key, kind in (("cast", "cast"), ("locations", "location"), ("props", "prop"), ("shots", "shot")):
        if not isinstance(s.get(key, []), list):
            errors.append(f"{key} must be a list")
            continue
        for x in s.get(key, []):
            errors += _fields(kind, str(x.get("id")) if kind == "shot" and isinstance(x, dict) else _label(kind, x), x)
    if errors:
        return errors                           # what follows reads every entry as an object
    for x in s.get("shots", []):
        if not isinstance(x.get("dialogue", []), list):
            errors.append(f"{x.get('id')}: dialogue must be a list")
            continue
        errors += [e for d in x.get("dialogue", []) for e in _fields("dialogue", f"{x.get('id')} dialogue", d)]
    if s.get("cover"):
        errors += _fields("cover", "cover", s["cover"])
    if errors:
        return errors
    shots = s.get("shots", [])
    if not shots:
        return ["script has no shots"]
    for key in ("shots", "locations", "cast", "props"):
        ids = [x.get("id") for x in s.get(key, [])]
        if any(not isinstance(i, str) or not i.strip() for i in ids):
            errors.append(f"{key}: missing id")
        elif len(set(ids)) != len(ids):
            errors.append(f"{key}: duplicate id")
    if errors:
        return errors
    errors += _types(s)
    if errors:
        return errors                           # what follows reads these fields as text and id lists
    assets = {a["id"] for a in p.assets()}
    cast = {c["id"] for c in s.get("cast", [])}
    locations = {loc["id"] for loc in s.get("locations", [])}
    for c in s.get("cast", []):
        if "asset" in c and c["asset"] not in assets:
            errors.append(f"cast {c['id']}: asset {c.get('asset')!r} not in brief")
        elif "asset" in c and any(c["id"] in x.get("cast", []) for x in shots) and not p.asset_path(c["asset"]).is_file():
            errors.append(f"cast {c['id']}: {p.asset_path(c['asset'])} is not there")
    props = {x["id"] for x in s.get("props", [])}
    for x in s.get("props", []):
        if not (x.get("name") or "").strip():
            errors.append(f"prop {x['id']}: name is required, the word the shots and places call it by")
        if "asset" in x and x["asset"] not in assets:
            errors.append(f"prop {x['id']}: asset {x['asset']!r} not in brief")
        elif "asset" in x and not p.asset_path(x["asset"]).is_file():
            errors.append(f"prop {x['id']}: {p.asset_path(x['asset'])} is not there")
        elif "asset" not in x and not (x.get("look_zh") or "").strip():
            errors.append(f"prop {x['id']}: look_zh must describe it (shape, colour, material, wear), or give an asset")
    for x in shots:
        sid = x["id"]
        if x.get("location") and x["location"] not in locations:
            errors.append(f"{sid}: unknown location {x['location']}")
        for who in x.get("cast", []):
            if who not in cast:
                errors.append(f"{sid}: unknown cast {who}")
        errors += [f"{sid}: unknown prop {i}" for i in x.get("props", []) if i not in props]
        timing = len(errors)
        for key in ("seconds", "window", "gen_seconds"):
            if key not in x and key != "seconds":
                continue
            value = x.get(key)
            if not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
                errors.append(f"{sid}: {key} must be a positive number")
            elif key == "gen_seconds" and not (render.GEN_MIN_SECONDS <= value <= render.GEN_MAX_SECONDS and int(value) == value):
                errors.append(f"{sid}: gen_seconds must be a whole number from {render.GEN_MIN_SECONDS} to {render.GEN_MAX_SECONDS}")
        length = render.gen_seconds(x) if len(errors) == timing else render.GEN_MAX_SECONDS
        for d in x.get("dialogue", []):
            if not isinstance(d.get("who"), str) or d["who"] not in cast | {"extra"}:
                errors.append(f"{sid}: unknown speaker {d.get('who')!r}")
            if not chars(d["line"]):
                errors.append(f"{sid}: empty line")
            at = d.get("at")
            if at is not None and not (isinstance(at, list) and len(at) == 2
                                       and all(isinstance(v, (int, float)) and math.isfinite(v) for v in at)
                                       and 0 <= at[0] < at[1] <= length):
                errors.append(f"{sid}: dialogue at must be [start, end] seconds inside the take")
        if "changes" in x and not x["changes"].strip():
            errors.append(f"{sid}: changes must describe the lasting change in words")
        if x.get("changes") and not x.get("location"):
            errors.append(f"{sid}: changes need a location")
        earlier = {y["id"] for y in shots[:shots.index(x)]}
        for ref in render._ids(x.get("continue_from")):
            if ref not in earlier:
                errors.append(f"{sid}: continue_from {ref!r} must be an earlier shot")
        lines = [spoken(d.get("line", "")) for d in x.get("dialogue", [])]
        for field in ("video_prompt", "acting", "must_show"):
            raw = x.get(field, "")
            for m in QUOTED.finditer(raw):
                # text on a sign or screen that someone reads out is written in the prompt and said in a line
                if spoken(m[1]) and any(spoken(m[1]) in line for line in lines) and not any(
                        w in raw[max(0, m.start() - 8):m.start()] for w in SCREEN_WORDS):
                    errors.append(f"{sid}: {field} quotes the line “{m[1]}”; lines belong in dialogue only "
                                  f"(the prompt would say it twice)")
    used = {x.get("location") for x in shots}
    for loc in s.get("locations", []):
        if loc["id"] in used and not (isinstance(loc.get("place"), str) and loc["place"].strip()):
            errors.append(f"location {loc['id']}: place must describe the place in words (Chinese): layout, furnishing, light")
    cover = s.get("cover") or {}
    if cover:
        if not (isinstance(cover.get("title"), str) and cover["title"].strip()):
            errors.append("cover: title is required")
        if cover.get("shot") and (not isinstance(cover["shot"], str) or cover["shot"] not in {x["id"] for x in shots}):
            errors.append(f"cover: unknown shot {cover['shot']}")
        if "at" in cover and not (isinstance(cover["at"], (int, float)) and cover["at"] >= 0):
            errors.append("cover: at must be seconds into the shot's clip")
        if "at" in cover and not cover.get("shot"):
            errors.append("cover: at needs shot (it counts seconds into that shot's clip)")
    errors += stage.problems(s)
    if not errors:
        total = sum(x["seconds"] for x in shots)
        if total > p.max_seconds + 1e-6:
            errors.append(f"the script plans {total:.1f}s, over the {p.max_seconds:g}s limit: cut {total - p.max_seconds:.1f}s "
                          f"of action or lines")
        errors += render.group_problems(s)
    if not errors:
        errors += stills.problems(s)
    if not errors:
        errors += render.take_problems(p, s)
        errors += variant_problems(p)
    return errors


def planned_seconds(s: dict) -> float:
    """How long the script runs at its natural pace: each shot's seconds, or its lines' when they take longer."""
    from boomer.drama import render
    return sum(max(float(x["seconds"]), render._spoken_seconds(x)) for x in s["shots"])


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
    if any((src.get("cover") or {}).get(k) != (s.get("cover") or {}).get(k) for k in ("title", "subtitle")):
        errors.append("variant changed cover text")
    return errors


QUOTED = re.compile(r'[“「‘"]([^”」’"\n]+)[”」’"]')
SCREEN_WORDS = ("显示", "写着", "屏幕", "面板", "字样", "标着", "牌", "字幕", "弹出", "数字")


OUT_OF_FRAME = ("画外", "不入画", "镜头外")
FAST_WORDS = ("高速", "飞速", "飞快", "极快", "全速", "猛冲", "直冲", "冲坡", "狂奔", "飞奔", "疾驰", "飞驰")
PASSING = ("掠过", "闪过", "擦过", "擦着", "冲出", "出画", "横穿", "飞过", "穿过", "唰唰", "甩在身后", "甩到身后")   # speed the viewer can see
SAME_SPEED = ("跟拍", "后退", "倒退", "跟着", "跟随", "推近")      # a camera travelling along: the subject hangs still in frame
FAST_REST = 2.0           # seconds a fast shot may run past its lines before the model fills them by moving slower
FIXTURES = ("门", "窗", "墙", "洞", "柱")        # part of the building: the place's own pictures hold their size


def is_fast(shot: dict) -> bool:
    """The script asks for fast travel in this shot."""
    return any(w in f"{shot.get('video_prompt') or ''}{shot.get('must_show') or ''}" for w in FAST_WORDS)


def sized_props(s: dict, shot: dict) -> list[dict]:
    """The props of the shot whose size the script gives."""
    return [x for x in s.get("props", []) if x["id"] in (shot.get("props") or []) and (x.get("size") or "").strip()]


def _speed_notes(s: dict) -> list[str]:
    """Fast shots written in a way that comes out as slow motion."""
    from boomer.drama import render
    out = []
    for x in s["shots"]:
        if not is_fast(x):
            continue
        text = f"{x.get('camera') or ''}{x.get('video_prompt') or ''}"
        if any(w in x.get("camera", "") for w in SAME_SPEED) and not any(w in text for w in PASSING):
            out.append(f"{x['id']}: 写的是高速，镜头却和它同速走，画面里没有东西掠过，拍出来像慢放：让近处的东西唰唰掠过，"
                       "或让它超过镜头、冲出画面")
        longest = max(float(x.get("seconds") or 0), float(x.get("gen_seconds") or 0))
        needed = max(render.GEN_MIN_SECONDS, render._spoken_seconds(x) + FAST_REST)
        if longest > needed + 0.05:
            out.append(f"{x['id']}: 高速动作留了 {longest:g} 秒，台词和动作约 {needed:g} 秒就够：多出来的时间模型会用放慢动作填满，"
                       "缩短 seconds 和 gen_seconds，或多写一个动作")
    return out


def _size_notes(s: dict) -> list[str]:
    """Things whose size will drift between takes: a prop with no size given, a big thing several shots are about that
    is not a prop."""
    from boomer.drama import stage
    shots, props, out = s["shots"], s.get("props", []), []
    blank = [x["name"] for x in props if not (x.get("size") or "").strip()
             and sum(1 for y in shots if x["id"] in (y.get("props") or []) and y.get("cast")) >= 2]
    if blank:
        out.append(f"{'、'.join(blank)} 没写 size：写真实尺寸和跟人比到哪（会蹲会躺的每种姿势都写），不然每次生成的大小都不一样，看片时也没有尺子")
    big: dict[str, list[str]] = {}
    for loc in s.get("locations", []):
        room = stage._stage(loc)
        for m in stage._marks(loc):
            name = (m.get("item") or "").lstrip("大小")
            wide = float(m.get("w") or 0) * float(room.get("width") or 6)
            if len(name) < 2 or name.endswith(FIXTURES) or max(wide, float(m.get("h") or 0)) < 1.5 \
                    or any(name in x["name"] or x["name"] in name for x in props):
                continue
            where = [x["id"] for x in shots if x.get("location") == loc["id"] and x.get("cast")
                     and name in " ".join(str(x.get(k) or "") for k in ("shot", "video_prompt", "must_show", "keyframe_prompt"))]
            if len(where) >= 2:
                big[name] = where
    out += [f"{name}（{'、'.join(where)}）是几镜都要拍的大件，没写进 props：没有参考图和 size，换个景别大小就会变"
            for name, where in big.items()]
    return out


def left_out(s: dict, shot: dict) -> list[str]:
    """Cast ids who are at the shot's place when it plays but are not in its `cast`: on the location's stage, or in the
    shots there both before and after it (within one stay at the place). The take is told to leave them out."""
    from boomer.drama import stage
    shots, cast = s.get("shots", []), shot.get("cast") or []
    here = shot.get("location")
    if not here or not cast:
        return []
    k = next(i for i, x in enumerate(shots) if x["id"] == shot["id"])
    first, last = k, k
    while first and shots[first - 1].get("location") == here:
        first -= 1
    while last + 1 < len(shots) and shots[last + 1].get("location") == here:
        last += 1
    seen = [{w for x in part for w in x.get("cast") or []} for part in (shots[first:k], shots[k + 1:last + 1])]
    present = seen[0] & seen[1]
    if stage.has_stage(s, here):
        marks = {m["who"] for m in stage.marks_at(s, shot) if m.get("who")}
        placed = {m["who"] for m in stage._marks(stage.location_of(s, here)) if m.get("who")} | marks
        present = marks | (present - placed)            # the stage knows who left
    return [c["id"] for c in s.get("cast", []) if c["id"] in present and c["id"] not in cast]


def _story_notes(s: dict) -> list[str]:
    """What a reader of the script would stop at: no cause written down, a thing or a person the shot talks about but
    is not given a picture of."""
    from boomer.drama import render, stage
    shots, out = s["shots"], []
    if not s.get("story"):
        out.append("没写 story：先用几句话写清谁想要什么、被什么挡住、怎么变、结果怎样，再对着它看每一镜")
    blank = [x["id"] for x in shots if not (x.get("logic") or "").strip()]
    if blank:
        out.append(f"{', '.join(blank)} 没写 logic：一句话写这镜因为上一镜的什么才发生；写不出来，多半是这镜和前面没关系")
    names = {c["id"]: c.get("name") or "" for c in s.get("cast", [])}
    props = {x["id"]: x["name"] for x in s.get("props", [])}
    unlisted = []
    for x in shots:
        text = " ".join(str(x.get(k) or "") for k in ("video_prompt", "must_show", "keyframe_prompt", "end_state", "changes"))
        missing = [n for i, n in props.items() if n in text and i not in x.get("props", [])]
        if missing:
            out.append(f"{x['id']}: 写到了{'、'.join(missing)}，没列进 props，这镜拿不到它的道具图")
        away = [n for i, n in names.items() if len(n) > 1 and n in str(x.get("video_prompt") or "")
                and i not in (x.get("cast") or [])]
        if away:
            out.append(f"{x['id']}: 动作里写到{'、'.join(away)}，cast 里没有：入画就加进去（不然长相会变），不入画就写明在画外")
        said_out = any(w in f"{x.get('video_prompt') or ''}{x.get('background') or ''}" for w in OUT_OF_FRAME)
        gone = [names.get(i) or i for i in left_out(s, x)]
        if gone and shot_size(x) not in ("大特写", "特写", "近景") and not said_out:
            unlisted.append(f"{x['id']} {'、'.join(gone)}")
    if unlisted:
        out.append(f"这时也在场，cast 没写，会拍成没有这个人：{'；'.join(unlisted)}。逐镜想这个景别看不看得到："
                   f"看得到就加进 cast，本来就在画外就在 background 写明「某某在画外」")
    seen: dict[str, set] = {}
    for loc in s.get("locations", []):
        marks = stage._marks(loc) + [m for x in shots if x.get("location") == loc["id"] for m in stage._marks(x)]
        for m in marks:
            if len(m.get("item") or "") > 1:
                seen.setdefault(m["item"], set()).add(loc["id"])
        standing = {m["who"] for m in marks if m.get("who")}
        absent = [n for i, n in names.items() if standing and i not in standing
                  and any(x.get("location") == loc["id"] and i in (x.get("cast") or []) for x in shots)]
        if absent:
            out.append(f"location {loc['id']}: 站位图上没有{'、'.join(absent)}，他们在这里的位置每次生成都可能不一样")
    for item, where in seen.items():
        if len(where) > 1 and not any(n in item or item in n for n in props.values()):
            out.append(f"{item}在 {'、'.join(sorted(where))} 都出现：是同一件就写进 props，不然每个地点会画成不同样子")
    takes = render.clip_groups(s)
    for a, b in zip(takes, takes[1:]):
        last = a["shots"][-1]
        if last.get("location") and last["location"] == b["shots"][0].get("location") and not last.get("end_state"):
            out.append(f"{last['id']}: 下一条 {b['id']} 接着在这里拍，写 end_state（结束时人在哪、手里拿着什么），它才接得上")
    return out


def notes(p: Project) -> list[str]:
    """Quick editing cues, never prerequisites for generation."""
    s, out = p.script(), []
    shots = s["shots"]
    spoken_total = planned_seconds(s)
    if spoken_total > p.max_seconds + 1e-6:
        out.append(f"with the lines at 4 characters a second the film runs about {spoken_total:.1f}s, over the "
                   f"{p.max_seconds:g}s limit: shorten lines, or the cut has to be squeezed")
    names = {c["id"]: c.get("name") or c["id"] for c in s.get("cast", [])}
    seen = set()
    for k, x in enumerate(shots):
        if not x.get("cast"):
            out.append(f"{x['id']}: no cast in frame -- keep an empty shot only if a shot with people can't show this")
        prev = shots[k - 1] if k else None
        moved = [w for w in x.get("cast", []) if prev and w in prev.get("cast", [])]
        if (moved and x.get("location") and x["location"] not in seen and prev.get("location") != x["location"]
                and not x.get("continue_from")):
            out.append(f"{x['id']}: {'、'.join(names.get(w, w) for w in moved)}从 {prev['id']} 来到新地点 {x['location']}，"
                       f"衣着和随身带的东西不接前面片段的画面（只照文字、定妆照和这里画的参考图）-- 要接住就写 continue_from: "
                       f"\"{prev['id']}\"（这次生成会等它拍完）")
        seen.add(x.get("location"))
        for d in x.get("dialogue", []):
            if off_screen(x, d):
                out.append(f"{x['id']}: {names.get(d['who'], d['who'])}不在本镜 cast 里，「{d['line']}」按画外音拍"
                           f"（只出声音、人不入画）-- 要他出镜就把他加进 cast")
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
    out += _story_notes(s) + _speed_notes(s) + _size_notes(s)
    from boomer.drama import stills
    for e in stills.entries(s):
        ready, why = stills.status(p, s, e)
        if not ready:
            shot = [x for x in e["shots"] if p.path("clips", f"{x}.mp4").exists()]
            wait = [x for x in e["shots"] if x not in shot]
            out.append(f"{e['id']}: {why} -- " + "; ".join(
                ([f"{', '.join(wait)} are not shot until it is accepted"] if wait else [])
                + ([f"{', '.join(shot)} were shot without it (reshoot them once it is accepted)"] if shot else [])
                + ([] if e["shots"] else ["the images built on it wait for it"]))
                + f" (stills {p.name}, look at stills/{e['id']}.board.jpg and stills/{e['id']}.png, then "
                f"--ok {e['id']} or draw it again)")
    return out


SIZES = ("大远景", "中全景", "中近景", "大特写", "远景", "全景", "中景", "近景", "特写")
MOVES = {"推": "推", "拉": "拉", "摇": "摇", "移": "移", "跟": "跟", "升": "升", "降": "升", "手持": "手持", "环绕": "环绕", "甩": "摇"}


def shot_sizes(shot: dict) -> list[str]:
    """Every size the shot names, in order (「中景推到近景」 names two)."""
    return re.findall("|".join(SIZES), shot.get("shot", ""))


def shot_size(shot: dict) -> str:
    text = shot.get("shot", "")
    return next((k for k in SIZES if k in text), "?")


def camera_moves(shot: dict) -> set:
    text = shot.get("camera", "")
    return {v for k, v in MOVES.items() if k in text}


def batch_notes(films: list[tuple[str, dict]]) -> list[str]:
    """The films of one batch side by side: how each opens and ends, then lines and music they share. The reader
    decides whether two are the same film twice."""
    import difflib
    out = []
    said = []
    for name, s in films:
        lines = [d["line"] for x in s["shots"] for d in x.get("dialogue", [])]
        said.append(lines)
        first = s["shots"][0]
        out.append(f"{name}：{s.get('logline') or s.get('title') or ''}｜开场 {first.get('must_show') or first.get('video_prompt') or ''}"
                   f"｜第一句「{lines[0] if lines else '无'}」｜最后一句「{lines[-1] if lines else '无'}」")
    shared: dict[str, list[str]] = {}               # a line of six characters or more -> the films that say it
    for (name, _), lines in zip(films, said):
        for line in lines:
            if chars(line) >= 6:
                same = next((k for k in shared if difflib.SequenceMatcher(None, spoken(k), spoken(line), autojunk=False)
                             .ratio() >= 0.8), line)
                shared.setdefault(same, []).append(name)
    out += [f"「{line}」在 {'、'.join(dict.fromkeys(names))} 里几乎一样" for line, names in shared.items()
            if len(set(names)) > 1]
    return out


def script_markdown(s: dict) -> str:
    """One review table, including any optional story notes, without a separate approval document."""
    story = s.get("story") or []
    shots = s["shots"]
    seconds = sum(x["seconds"] for x in shots)
    rows = [f"# {s.get('title', '')}（{seconds:g}s）", s.get("logline", ""), ""]
    rows += [f"{i}. {line}" for i, line in enumerate(story if isinstance(story, list) else [story], 1)]
    must_know = s.get("must_know") or []
    rows += [f"- {item.get('shot', '')} 交代 {item.get('fact', '')}" if isinstance(item, dict) else f"- {item}"
             for item in (must_know if isinstance(must_know, list) else [must_know])]
    rows += [f"- 道具 {x.get('name') or x['id']}：{x.get('look_zh') or x.get('asset')}"
             + (f"；大小：{x['size']}" if x.get("size") else "") for x in s.get("props", [])]
    rows += ["", "| 镜 | 秒 | 节拍 | 因果 | 景别与运镜 | 入画（在场没入画） | 画面 | 台词 | 配乐 |", "|---|---|---|---|---|---|---|---|---|"]
    names = {c["id"]: c.get("name", c["id"]) for c in s.get("cast", [])}
    for sh in shots:
        lines = " / ".join(f"{names.get(d['who']) or d.get('speaker') or d['who']}「{d['line']}」"
                           for d in sh.get("dialogue", []))
        away = left_out(s, sh)
        who = "、".join(names.get(w, w) for w in sh.get("cast") or []) + (
            f"（{'、'.join(names.get(w, w) for w in away)}）" if away else "")
        picture = " ".join(sh[k] for k in ("must_show", "video_prompt") if sh.get(k))
        cells = [sh["id"], sh["seconds"], sh.get("beat", ""), sh.get("logic", ""), f"{sh.get('shot', '')} {sh.get('camera', '')}",
                 who, picture, lines, sh.get("music", "suspense")]
        rows.append("| " + " | ".join(str(c).replace("|", "/").replace("\n", " ") for c in cells) + " |")
    cover = s.get("cover") or {}
    rows += ["", f"**封面** {cover.get('title', '')} {cover.get('subtitle', '')}", s.get("review_notes", "")]
    return "\n".join(rows)
