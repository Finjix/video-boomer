"""Picture review of each take: what the script says must be seen, automatic hints at likely faults, and boards of
the faces, the continuity and the suspect moments to look at closely.

The reviewer judges the picture by eye. `prepare` (run when a take lands, and by `look`/`qa`) measures each clip:
cuts the model made inside the shot, frozen stretches, a take that hardly moves, flashes, black frames and fades, a
length far from the plan, a group cut that had to be placed blind, text the model drew (boomer.drama.glyphs: a
burned-in subtitle, a watermark, stray writing, text on someone), who is in the frame (boomer.drama.faces against the
character sheets: a lead missing, someone who should not be there, a character twice in one frame, a stranger, more
faces than the shot has people), a shot size far from the script, and whose mouth moves while a line is spoken. The
hints go to clips/<shot>.look.json, each with the stretch it covers (t to until), and the board to
clips/<shot>.look.jpg. `run` prints them under the shot's checklist, compares each person's face across the shots and
draws review/people.jpg (every person's face and costume in every shot, side by side) and review/places.jpg (the
same for every location and prop), and review/film.jpg, the whole film in order with who should be in each shot. The
verdict is recorded with `note` (picture_ok / picture_issues, who was seen in a shot of several people, and `touch`: what
people touch and what is in front) against this exact take, once `look` has shown it.
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
from pathlib import Path

from boomer.drama import creative, dialogue, faces, glyphs, media, stage, takes
from boomer.drama.project import Project, read, version, write

FREEZE_DIFF = 0.15        # a frame this close to the one before is a copy
FREEZE_FRAMES = 8         # this many copies in a row inside the moving part: the picture stops
STILL_MEDIAN = 0.2        # median frame difference under this: the whole take hardly moves (real takes: 0.37-2.4)
SLOW_PACE = 0.16          # a shot written as fast whose picture moves less than this (media.pace; slow-looking real takes:
                          # 0.09-0.15, ones that look fast: 0.16-0.33)
SLOW_STRETCH = 0.1        # ... or less than this for a whole second of it, however fast the rest is
SCALE_DRIFT = 1.25        # a prop judged this many times larger or smaller than in the film's other shots changed size
FLASH_LEVEL = 10.0        # a jump of mean luma (0-255) that comes back within 3 frames: a flash
STRIPS = 5                # 6 fps strips drawn around motion hints, the most telling kinds first
SUDDEN_STEP = 25.0       # mean colour change (0-255) of a small block within 3 frames that counts as sudden ...
SUDDEN_CALM = 10.0       # ... when it changed less than this over the 3 frames before
SUDDEN_WIDE = 0.25       # more of the picture than this at once is a cut or a change of light, not a thing
SPOTS = 3                # places per shot drawn large because the picture changes most suddenly there
CROWD_WORDS = ("群演", "路人", "人群", "众人", "行人", "顾客", "观众", "围观", "排队")
# height of the largest face over the frame height, per shot size, and how far off is reported
SIZE_RATIO = {"大特写": (0.45, 1.0), "特写": (0.3, 0.7), "近景": (0.2, 0.45), "中近景": (0.15, 0.36),
              "中景": (0.08, 0.25), "中全景": (0.05, 0.16), "全景": (0.0, 0.12), "远景": (0.0, 0.07),
              "大远景": (0.0, 0.05)}
SIZE_SLACK = 1.6
DRIFT = 0.45              # a person's face in one shot this little like the same person in the location's other shots
GONE_SECONDS = 1.0        # someone not recognised for this long to the end of the shot, while others are, may have vanished
SPEAKER = 1.5             # someone else's mouth moves this many times more than the speaker's during a line ...
SPEAKER_GAP = 0.12        # ... and by at least this much
SPEAKER_SAMPLES = 6       # mouth samples of each face needed during the line
AVOID = {"subtitle", "text", "flash", "black", "still"}        # stretches no later take may copy
DOUBT = {"extra", "twin", "stranger", "count", "freeze", "worn"}  # ... nor these, where there is a choice
GENERIC = ("字幕、乱码文字或水印", "手指、手臂和腿是否畸形或多出来", "脸和服装是否跟定妆照一致、前后镜头是否换了样",
           "穿模：东西从人身上冒出来，手、身体、衣服、道具、墙和家具互相穿过，前后遮挡中途颠倒；人或道具凭空出现、消失", "人和物比例是否真实、和前后镜头是否一样大", "视线方向和左右关系是否接得上",
           "口型是否对上说话的人", "动作有没有做完、做对")
_GALLERIES: dict = {}
_GALLERY_LOCK = threading.Lock()
_CLIP_LOCKS: dict = {}
_CLIP_GUARD = threading.Lock()


def record_path(p: Project, sid: str) -> Path:
    return p.path("clips", f"{sid}.look.json")


def _clip_lock(clip: Path) -> threading.Lock:
    """One measurement per clip at a time (the QA pool and a take that wants relay frames may ask together)."""
    with _CLIP_GUARD:
        return _CLIP_LOCKS.setdefault(str(clip), threading.Lock())


def _sheets(p: Project, s: dict) -> dict[str, Path]:
    out = {}
    for c in s.get("cast", []):
        if c.get("asset"):
            try:
                out[c["id"]] = p.asset_path(c["asset"])
            except KeyError:
                pass
    return out


def _gallery(sheets: dict[str, Path]) -> tuple[dict[str, list], list]:
    key = tuple(sorted((who, str(path), path.stat().st_mtime_ns) for who, path in sheets.items()))
    with _GALLERY_LOCK:
        if key not in _GALLERIES:
            _GALLERIES[key] = faces.gallery(sheets)
        return _GALLERIES[key]


def _names(s: dict) -> dict[str, str]:
    return {c["id"]: c.get("name") or c["id"] for c in s.get("cast", [])}


def checklist(s: dict, shot: dict) -> list[str]:
    """What the script says this shot must show, as lines to tick off on the frames."""
    names = _names(s)
    looks = {c["id"]: c.get("look_zh") or "" for c in s.get("cast", [])}
    rows = [f"景别运镜：{shot.get('shot', '')}{'，' + shot['camera'] if shot.get('camera') else ''}"]
    cast = shot.get("cast", [])
    if cast:
        rows.append(f"出镜 {len(cast)} 人，从头到尾数一遍：" + "、".join(f"{names.get(w, w)}（{looks.get(w, '')}）" if looks.get(w) else names.get(w, w)
                                       for w in cast))
        away = creative.left_out(s, shot)
        if away:
            rows.append("在场但没写进 cast：" + "、".join(names[w] for w in away)
                        + "。对照前后镜，这个构图里该看得到却没有，就记成画面问题")
        others = [names[c["id"]] for c in s.get("cast", []) if c["id"] not in cast and c["id"] not in away]
        if others:
            rows.append("不该出现：" + "、".join(others) + "，以及长得像主演的群演")
    props = [x for x in s.get("props", []) if x["id"] in shot.get("props", [])]
    if props:
        rows.append("道具（样式、颜色和新旧跟道具图、前后镜头一致）：" + "、".join(
            f"{x.get('name') or x['id']}" + (f"（{x['look_zh']}）" if x.get("look_zh") else "") for x in props))
    sized = creative.sized_props(s, shot)
    if sized:
        rows.append("大小（拿旁边的人当尺子量，再和前后镜头比，用 scale 记下量出的米数）：" + "、".join(
            f"{x['name']} {x['id']}（{x['size']}）" for x in sized))
    if creative.is_fast(shot):
        rows.append("速度：看起来要真的快，近处有东西掠过；像慢放、飘着走就记成画面问题")
    for field, label in (("video_prompt", "动作"), ("must_show", "必须拍清"), ("acting", "表演"),
                         ("end_state", "结束时"), ("changes", "本镜造成的持久变化"), ("background", "背景")):
        if shot.get(field):
            rows.append(f"{label}：{shot[field]}")
    held = stage.changes_before(s, shot)
    if held:
        rows.append("这里已经发生、不能复原：" + "；".join(text for _, text in held))
    order = s.get("shots", [])
    k = next((i for i, x in enumerate(order) if x["id"] == shot["id"]), 0)
    if k and order[k - 1].get("end_state"):
        rows.append(f"接上一镜 {order[k - 1]['id']}：{order[k - 1]['end_state']}")
    for d in shot.get("dialogue", []):
        who = names.get(d.get("who")) or d.get("speaker") or "画面中的人"
        if creative.off_screen(shot, d):
            rows.append(f"台词：{who}「{d['line']}」，画外音：{who}不入画，画面里的人不对这句口型")
        else:
            rows.append(f"台词：{who}「{d['line']}」，口型对上说话人")
    rows.append("通查：" + "；".join(GENERIC))
    return rows


def spans(rec: dict, kinds, pad: float = 0.0) -> list[tuple[float, float]]:
    """(start, end) seconds of the record's hints of these kinds."""
    return [(max(0.0, h["t"] - pad), h.get("until", h["t"]) + pad) for h in rec.get("hints", []) if h["kind"] in kinds]


# ---------------------------------------------------------------- hints

def _runs(indices: list[int]) -> list[tuple[int, int]]:
    out = []
    for i in indices:
        if out and i == out[-1][1]:
            out[-1] = (out[-1][0], i + 1)
        else:
            out.append((i, i + 1))
    return out


def _motion_hints(diffs: list[float], levels: list[float], spreads: list[float], rate: float) -> list[dict]:
    hints = []
    n = len(diffs)
    head, tail = media.dark_edges(levels, spreads) if n >= 4 else (0, 0)
    black = [i for i in range(head, n - tail) if media.blank(levels[i], spreads[i])]
    dark = set(range(head)) | set(range(n - tail, n)) | set(black)
    peaks = media.cut_peaks(diffs)
    for i in peaks:
        if i in dark or i - 1 in dark:
            continue                                  # reported as black below
        hints.append({"t": round(i / rate, 2), "kind": "cut",
                      "text": f"{i / rate:.2f}s 镜头里自己硬切了：前后是两个构图，剪辑只能取一侧，看切过去的那几帧"})
    if head:
        hints.append({"t": 0.0, "until": round(head / rate, 2), "kind": "black",
                      "text": f"0.00–{head / rate:.2f}s 开头是黑场或从黑里淡入：剪辑会去掉，看去掉后动作是否完整"})
    if tail:
        hints.append({"t": round((n - tail) / rate, 2), "until": round(n / rate, 2), "kind": "black",
                      "text": f"{(n - tail) / rate:.2f}s 起结尾是黑场或淡出到黑：剪辑会去掉，看去掉后动作是否完整"})
    for a, b in _runs(black):
        hints.append({"t": round(a / rate, 2), "until": round(b / rate, 2), "kind": "black",
                      "text": f"{a / rate:.2f}–{b / rate:.2f}s 中间黑了一下：这段不能用，剪开它或重拍"})
    body = sorted(diffs[1:])
    moving = [i for i, d in enumerate(diffs[1:], 1) if d >= FREEZE_DIFF and i not in dark]
    if n >= 8 and (not moving or body[len(body) // 2] < STILL_MEDIAN):
        hints.append({"t": 0.0, "until": round(n / rate, 2), "kind": "still",
                      "text": "整镜几乎不动：像一张静帧或照搬了参考图，看人有没有在动、口型有没有对上"})
    elif moving:
        run = 0
        for i in range(moving[0], moving[-1] + 1):
            run = run + 1 if diffs[i] < FREEZE_DIFF else 0
            if run == FREEZE_FRAMES:
                start = i - run + 1
                end = next((j for j in range(i, moving[-1] + 1) if diffs[j] >= FREEZE_DIFF), moving[-1])
                hints.append({"t": round(start / rate, 2), "until": round(end / rate, 2), "kind": "freeze",
                              "text": f"{start / rate:.2f}–{end / rate:.2f}s 画面定住不动（中间又动起来）"})
    for i in range(1, len(levels) - 1):
        jump = levels[i] - levels[i - 1]
        if abs(jump) >= FLASH_LEVEL and i not in peaks and i not in dark and any(
                abs(levels[j] - levels[i - 1]) < FLASH_LEVEL / 3 for j in range(i + 1, min(len(levels), i + 4))):
            hints.append({"t": round(i / rate, 2), "until": round((i + 3) / rate, 2), "kind": "flash",
                          "text": f"{i / rate:.2f}s 亮度突然{'变亮' if jump > 0 else '变暗'}又回来：闪了一下"})
    return hints


def _plan_hints(p: Project, sid: str, seconds: float) -> list[dict]:
    src = read(p.path("clips", f"{sid}.src.json"), {})
    if not src:
        return []
    info = src.get("kept") or read(p.path("clips", "groups", f"{src['group']}.json"), {})
    hints = []
    planned = info.get("planned", [])
    if src["index"] < len(planned):
        a, b = planned[src["index"]]
        plan = b - a
        if seconds < 0.6 * plan or seconds > 1.6 * plan:
            hints.append({"t": 0.0, "kind": "length",
                          "text": f"这一镜 {seconds:.1f}s，计划 {plan:.1f}s：可能漏拍、和邻镜并成一镜，或动作拖沓"})
    for c in info.get("cuts", []):
        if c.get("found") is None and c["cut"] in (src["index"], src["index"] + 1):
            where = "开头" if c["cut"] == src["index"] else "结尾"
            at = src["start"] if where == "开头" else src["end"]          # where the take was split, in the group clip
            hints.append({"t": 0.0 if where == "开头" else round(seconds, 2), "kind": "split",
                          "text": f"{where}的分镜切点没找到硬切，在组片段的 {at:.2f}s 切开（计划 {c['planned']:.2f}s）："
                                  f"看是否切在动作中间；这一镜长度也不对时，对照 clips/groups/{src['group']}.mp4 看切没切错镜"})
    return hints


def _text_hints(found: list[dict], size: tuple[int, int]) -> list[dict]:
    hints = []
    width, height = size
    for f in found:
        x, y, w, h = f["box"]
        where = ("上" if y + h / 2 < height / 3 else "下" if y + h / 2 > height * 2 / 3 else "中") + \
                ("左" if x + w / 2 < width / 3 else "右" if x + w / 2 > width * 2 / 3 else "")
        span = f"{f['t']:.2f}–{f['until']:.2f}s"
        base = {"t": f["t"], "until": f["until"], "face": f}
        if f["subtitle"]:
            hints.append({**base, "kind": "subtitle",
                          "text": f"{span} 画面下方居中有一行字，像模型烧进去的字幕：这段不能用，剪开它或重拍"})
        elif f.get("person"):
            hints.append({**base, "kind": "worn",
                          "text": f"{span} 人身上或身后有字（{f['score']:.2f}）：定妆照上就有的衣服印花、脚本写明的字不算；"
                                  "看是不是招牌上的乱码或多出来的字"})
        else:
            hints.append({**base, "kind": "text",
                          "text": f"{span} 画面{where}部有字（{f['score']:.2f}）：看是不是乱码、水印或脚本没写的字；"
                                  "脚本写明的牌子不算，也可能是花纹误报"})
    return hints


def _face_hints(s: dict, shot: dict, found: list[dict], gallery: dict) -> list[dict]:
    names = _names(s)
    cast = set(shot.get("cast", []))
    hints = []
    others: dict[str, list[dict]] = {}
    for f in found:
        if f["who"] and f["who"] not in cast:
            others.setdefault(f["who"], []).append(f)
    for who, fs in others.items():
        if len(fs) >= 2:
            best = max(fs, key=lambda f: f["sim"])
            hints.append({"t": fs[0]["t"], "until": fs[-1]["t"], "kind": "extra", "face": best,
                          "text": f"{fs[0]['t']:.2f}–{fs[-1]['t']:.2f}s 有张脸像{names.get(who, who)}（相似度 {best['sim']:.2f}），"
                                  f"脚本里这一镜没有{names.get(who, who)}：多出来的人，或群演长成了主演"})
    by_frame: dict[int, list[dict]] = {}
    for f in found:
        by_frame.setdefault(f["frame"], []).append(f)
    twins = {}
    for k, fs in by_frame.items():
        seen = {}
        for f in fs:
            if f["who"]:
                if f["who"] in seen:
                    twins.setdefault(f["who"], (f["t"], seen[f["who"]], f))
                seen[f["who"]] = f
    for who, (t, a, b) in twins.items():
        hints.append({"t": t, "kind": "twin", "face": b,
                      "text": f"{t:.2f}s 同一帧里两张脸都像{names.get(who, who)}（{a['sim']:.2f} / {b['sim']:.2f}）：角色分身"})
    # the shot's people without a character sheet match nobody: in each frame the largest unrecognised faces are taken
    # to be them, and only the faces beyond them can be strangers or surplus faces (the stranger and count hints)
    unsheeted = sum(not gallery.get(w) for w in cast)
    beyond = {k: sorted((f for f in fs if f["who"] is None and f["box"][3] >= 72), key=lambda f: -f["box"][3])[unsheeted:]
              for k, fs in by_frame.items()}
    strangers = [f for k in sorted(beyond) for f in beyond[k] if f["sim"] < faces.STRANGER]
    if len(strangers) >= 2 and any(gallery.get(w) for w in cast):
        best = max(strangers, key=lambda f: f["box"][3])
        besides = f"，每帧最大的 {unsheeted} 张认不出的脸当作本镜没有定妆照的人" if unsheeted else ""
        hints.append({"t": strangers[0]["t"], "until": strangers[-1]["t"], "kind": "stranger", "face": best,
                      "text": f"{strangers[0]['t']:.2f}–{strangers[-1]['t']:.2f}s 有张脸不像任何定妆照（最高 {best['sim']:.2f}"
                              f"{besides}）：多出来的人，或主演的脸走样了；脚本里写了群演就看他是否像主演"})
    # more faces than the shot has people, and the surplus is nobody the reviewer has been told about yet
    text = " ".join(str(shot.get(k, "")) for k in ("shot", "video_prompt", "background", "must_show"))
    crowd = any(w in text for w in CROWD_WORDS)
    surplus = [k for k, fs in sorted(by_frame.items()) if sum(f["box"][3] >= 72 for f in fs) > len(cast) and beyond[k]]
    if len(surplus) >= 3 and not crowd and not any(h["kind"] in ("extra", "stranger") for h in hints):
        unknown = [f for k in surplus for f in beyond[k]]
        best = max(unknown, key=lambda f: f["box"][3])
        most = max(sum(f["box"][3] >= 72 for f in by_frame[k]) for k in surplus)
        near = f"（最像{names.get(best['near'], best['near'])} {best['sim']:.2f}）" if best.get("near") else ""
        first, last = by_frame[surplus[0]][0]["t"], by_frame[surplus[-1]][0]["t"]
        hints.append({"t": first, "until": last, "kind": "count", "face": best,
                      "text": f"{first:.2f}–{last:.2f}s 画面里有 {most} 张脸，脚本这一镜只有 {len(cast)} 人，"
                              f"多出的脸认不出是谁{near}：多出来的人，或群演长得像主演"})
    large = [f for f in found if f["box"][3] >= 100]
    for who in shot.get("cast", []):
        if gallery.get(who) and len(large) >= 3 and not any(f["who"] == who for f in found):
            near = max((f for f in found if f["near"] == who), key=lambda f: f["sim"], default=None)
            hints.append({"t": near["t"] if near else 0.0, "kind": "missing", "face": near,
                          "text": f"整镜没认出{names.get(who, who)}的脸"
                                  + (f"（最像的一张 {near['sim']:.2f}）" if near else "")
                                  + "：背身、遮挡、没入画，或长相变了"})
    if not any(h["kind"] == "missing" for h in hints):
        hints += _fewer_hints(names, shot.get("cast", []), by_frame)
    return hints


def _fewer_hints(names: dict, cast: list, by_frame: dict[int, list[dict]]) -> list[dict]:
    """Fewer people than the shot should have: never that many faces at once, or someone recognised early on who is
    not seen again while others still are."""
    if len(cast) < 2 or len(by_frame) < 3:
        return []
    hints = []
    most = max(len(fs) for fs in by_frame.values())
    if most < len(cast):
        hints.append({"t": 0.0, "kind": "fewer",
                      "text": f"同一帧里最多看到 {most} 张脸，这一镜该有 {len(cast)} 人：背身、遮挡，还是少了人，逐个数一遍"})
    for who in cast:
        mine = [k for k, fs in by_frame.items() if any(f["who"] == who for f in fs)]
        after = sorted(k for k in by_frame if mine and k > max(mine))
        if len(mine) < 3 or len(after) < 4:
            continue
        last, end = by_frame[max(mine)][0]["t"], by_frame[after[-1]][0]["t"]
        if end - last >= GONE_SECONDS and all(len(by_frame[k]) < len(cast) for k in after):
            hints.append({"t": last, "until": end, "kind": "gone",
                          "text": f"{last:.2f}s 之后没再认出{names.get(who, who)}，别人还在：转身、走开，还是凭空消失了"})
    return hints


def _pace_hint(shot: dict, clip: Path) -> list[dict]:
    """A shot the script wants fast whose picture hardly moves, all of it or for a second of it."""
    from statistics import median
    if not creative.is_fast(shot):
        return []
    try:
        steps = media.pace(clip)
    except ImportError:
        return []
    if not steps:
        return []
    speed, second = median(steps), media.PACE_FPS
    if speed < SLOW_PACE:
        return [{"t": 0.0, "kind": "slow", "text": f"脚本写的是高速，画面每秒只移动 {speed:.0%} 个画面高：像不像慢放"
                                                   f"（看着快的镜头在 {SLOW_PACE:.0%} 以上）"}]
    slow = [k for k in range(len(steps) - second + 1) if median(steps[k:k + second]) < SLOW_STRETCH]
    if not slow:
        return []
    a, b = slow[0] / second, (slow[-1] + second) / second
    return [{"t": a, "until": b, "kind": "slow", "text": f"脚本写的是高速，{a:.1f}–{b:.1f}s 画面几乎不往前走：这一段像不像慢放"}]


def _size_hint(shot: dict, found: list[dict], samples: int, height: int) -> list[dict]:
    """The script's shot size against the largest face: only a size far off is reported (wide shots often show no
    face big enough to measure, and over-the-shoulder shots have a head in the way)."""
    size = creative.shot_size(shot)
    if size not in SIZE_RATIO or len(set(creative.shot_sizes(shot))) > 1 or not samples or any(w in shot.get("shot", "") for w in ("过肩", "背影", "反打")):
        return []
    largest: dict[int, int] = {}
    for f in found:
        largest[f["frame"]] = max(largest.get(f["frame"], 0), f["box"][3])
    if len(largest) < max(3, samples / 3):
        return []
    ratio = sorted(largest.values())[len(largest) // 2] / height
    lo, hi = SIZE_RATIO[size]
    if ratio > hi * SIZE_SLACK:
        word = "近"
    elif ratio < lo / SIZE_SLACK:
        word = "远"
    else:
        return []
    return [{"t": 0.0, "kind": "size", "text": f"脚本是{size}，最大的脸占画面高的 {ratio:.0%}：拍得比{size}{word}很多，看景别对不对"}]


def _speaker_hints(s: dict, shot: dict, lines: list[dict], motion: dict) -> list[dict]:
    """A line whose scripted speaker's mouth hardly moves while another person's does: lips on the wrong face."""
    names = _names(s)
    hints = []
    scripted = shot.get("dialogue", [])
    if len(scripted) != len(lines):
        return hints
    for d, line in zip(scripted, lines):
        if creative.off_screen(shot, d):
            continue                              # an off-screen voice: nobody in frame is meant to say it
        who = d.get("who")
        inside = {w: [v for t, v in m if line["start"] <= t <= line["end"]] for w, m in motion.items()}
        mine = inside.get(who, [])
        if len(mine) < SPEAKER_SAMPLES:
            continue                              # the speaker's mouth is not in view: off-screen or turned away
        level = sum(mine) / len(mine)
        for other, vs in inside.items():
            if other == who or len(vs) < SPEAKER_SAMPLES:
                continue
            theirs = sum(vs) / len(vs)
            if theirs >= SPEAKER * level and theirs - level >= SPEAKER_GAP:
                hints.append({"t": round(line["start"], 2), "until": round(line["end"], 2), "kind": "speaker",
                              "text": f"{line['start']:.2f}–{line['end']:.2f}s「{d['line']}」该{names.get(who, who)}说，"
                                      f"{names.get(other, other)}的嘴动得更多（{theirs:.2f} 对 {level:.2f}）：看口型是不是对错了人"})
    return hints


# ---------------------------------------------------------------- measuring a take

def _previous_here(p: Project, s: dict, shot: dict) -> str | None:
    """The shot before this one at its location that has a clip."""
    order = s.get("shots", [])
    k = next(i for i, x in enumerate(order) if x["id"] == shot["id"])
    for x in reversed(order[:k]):
        if shot.get("location") and x.get("location") == shot.get("location") and p.path("clips", f"{x['id']}.mp4").exists():
            return x["id"]
    return None


def _speaker_lines(qa: dict, shot: dict, timed: list[dict] | None = None) -> list[dict]:
    """The line times the speaker check pairs with the script's lines: the listener's when they recorded one time per
    scripted line, else the times they were heard at (`dialogue.heard_lines`) or the draft placed by sound energy;
    none when the listener heard none."""
    scripted = len(shot.get("dialogue", []))
    heard = [dict(l) for l in qa.get("lines") or [] if l.get("text")]
    if "lines" in qa and not heard:
        return []
    draft = [dict(l) for l in qa.get("draft_lines") or [] if l.get("text")]
    return next((rows for rows in (heard, timed, draft) if rows and len(rows) == scripted), [])


def sudden(clip: Path) -> list[dict]:
    """Where to look closely: the places whose picture changes most suddenly from a calm state, largest first, as
    {"t", "box" (x, y, w, h as shares of the frame)}. A thing popping out of someone's body is among them, but so are
    ordinary quick moves, so this only picks what the board enlarges and is not a hint."""
    import cv2
    import numpy as np
    v = next(x for x in media.probe(clip)["streams"] if x["codec_type"] == "video")
    w, h = int(v["width"]), int(v["height"])
    cols, rows = (18, max(1, round(18 * h / w))) if w <= h else (max(1, round(18 * w / h)), 18)
    raw = subprocess.run([media.FFMPEG, "-v", "error", "-i", str(clip), "-map", "0:v:0", "-vf",
                          f"fps=24,scale={cols}:{rows}:flags=area", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                         capture_output=True).stdout
    size = cols * rows * 3
    n = len(raw) // size
    f = np.frombuffer(raw[:n * size], np.uint8).reshape(n, rows, cols, 3).astype(np.float32)
    found = []
    for t in range(4, n - 2):
        step = np.abs(f[t + 2] - f[t - 1]).mean(-1) > SUDDEN_STEP
        mask = step & (np.abs(f[t - 1] - f[t - 4]).mean(-1) < SUDDEN_CALM)
        if not mask.any() or step.mean() > SUDDEN_WIDE:
            continue
        _, _, stats, _ = cv2.connectedComponentsWithStats(mask.astype(np.uint8), connectivity=4)
        x, y, bw, bh, area = max(stats[1:].tolist(), key=lambda r: r[4])
        if area >= 4:
            found.append((area, t, (x / cols, y / rows, bw / cols, bh / rows)))
    out = []
    for area, t, box in sorted(found, key=lambda r: (-r[0], r[1])):
        if all(abs(t - o["frame"]) > 8 for o in out):
            out.append({"frame": t, "t": round(t / 24, 2), "box": box})
        if len(out) == SPOTS:
            break
    return sorted(out, key=lambda o: o["t"])


def _inputs(p: Project, s: dict, shot: dict, sheets: dict, vision: bool, lines: list[dict]) -> dict:
    """Everything besides the clip that the record depends on: a change re-measures the take (the verdict stays)."""
    prev = _previous_here(p, s, shot)
    refs = takes.refs_path(p, shot["id"])
    return {"vision": vision, "spots": 1,
            "sheets": sorted([who, str(path), path.stat().st_mtime_ns] for who, path in sheets.items()),
            "cast": sorted(shot.get("cast", [])),
            # the script text the hints read: names, the shot size and crowd words, who says which line
            "names": _names(s),
            "script": {k: shot.get(k) for k in ("shot", "video_prompt", "background", "must_show")},
            "dialogue": [[d.get("who"), d.get("line")] for d in shot.get("dialogue", [])],
            "lines": [[round(l["start"], 2), round(l["end"], 2)] for l in lines],
            "previous": [prev, version(p.path("clips", f"{prev}.mp4"))] if prev else None,
            "refs": version(refs) if refs.exists() else None}


def prepare(p: Project, shot: dict, force: bool = False) -> dict:
    """Measure the take and draw its board; reuse the record while the clip and its inputs are unchanged (the
    verdict stays with the take)."""
    sid = shot["id"]
    clip = p.path("clips", f"{sid}.mp4")
    with _clip_lock(clip):
        record = record_path(p, sid)
        old = read(record, {})
        current = version(clip)
        s = p.script()
        sheets = _sheets(p, s)
        vision = os.environ.get("VIDEO_BOOMER_VISION", "1") != "0"     # 0: motion and plan hints only
        qa = read(clip.with_suffix(".qa.json"), {})
        lines = _speaker_lines(qa, shot, dialogue.heard_lines(shot, dialogue.heard(p, sid, qa))) \
            if qa.get("source") == current else []
        inputs = _inputs(p, s, shot, sheets, vision, lines)
        if old.get("source") == current and not force and (
                old.get("inputs") == inputs
                # detection failed last time and its models already failed to load in this run: no retry until the next
                or (vision and faces._FAILED and old.get("inputs") == dict(inputs, vision="failed"))):
            return old
        diffs, levels, spreads = media.signal(clip, spread=True)
        rate = media.fps(clip)
        seconds = len(diffs) / rate if diffs else media.duration(clip)
        hints = _motion_hints(diffs, levels, spreads, rate) + _plan_hints(p, sid, seconds) + _pace_hint(shot, clip)
        samples, found, motion = [], [], {}
        state = "off"
        if vision:
            base = list(hints)
            try:
                gallery, prints = _gallery(sheets) if sheets else ({}, [])
                samples = faces.frames(clip)
                everyone = faces.scan(samples, gallery, prints) if samples else []
                people = {}
                for f in everyone:
                    people.setdefault(f["frame"], []).append(f["box"])
                if samples:
                    hints += _text_hints(glyphs.scan(samples, people), samples[0][1].shape[1::-1])
                found = [f for f in everyone if not f["print"]]
                hints += _face_hints(s, shot, found, gallery)
                if samples:
                    hints += _size_hint(shot, found, len(samples), samples[0][1].shape[0])
                seen = [l for d, l in zip(shot.get("dialogue", []), lines) if not creative.off_screen(shot, d)]
                if seen and any(gallery.get(d.get("who")) and not creative.off_screen(shot, d) for d in shot["dialogue"]):
                    motion = faces.mouths(clip, [(l["start"], l["end"]) for l in seen], gallery, prints)
                    hints += _speaker_hints(s, shot, lines, motion)
                state = "on"
            except Exception as error:      # the hints are an aid: without them the take is still looked at
                state = f"failed: {type(error).__name__}: {error}"
                inputs["vision"] = "failed"  # the next look tries again
                samples, found = [], []      # ... and no hint made before the error points at the dropped samples
                hints = base + [{"t": 0.0, "kind": "vision",
                                 "text": f"人脸和文字检测没运行（{error}）：多出来的人、字幕和换脸只能靠眼睛看"}]
        board = clip.with_suffix(".look.jpg")
        _board(p, s, shot, sheets, samples, found, hints, clip, board)
        people = {}
        for f in found:
            if f["who"]:
                row = people.setdefault(f["who"], {"count": 0, "best": 0.0, "faces": []})
                row["count"] += 1
                row["faces"].append(f)
                if f["sim"] >= row["best"]:
                    row.update(best=f["sim"], t=f["t"], box=f["box"])
        for row in people.values():
            mean = sum(f["feature"] for f in row.pop("faces"))
            row["feature"] = [round(float(v), 4) for v in mean / max(1e-6, float((mean @ mean) ** 0.5))]
        result = {"source": current, "inputs": inputs, "vision": state, "seconds": round(seconds, 3),
                  "board": board.relative_to(p.dir).as_posix(),
                  "hints": [{k: v for k, v in h.items() if k != "face"} for h in sorted(hints, key=lambda h: h["t"])],
                  "people": people, "picture_ok": None, "picture_issues": []}
        if old.get("source") == current:
            result.update({k: old[k] for k in ("picture_ok", "picture_issues", "seen", "scale", "touch", "shown") if k in old})
        write(record, result)
        return result


def status(rec: dict) -> str:
    if not rec:
        return "画面待看"
    if rec.get("picture_ok") is False or rec.get("picture_issues"):
        return "画面有问题"
    if rec.get("picture_ok") is True:
        return "画面已看"
    return "画面待看"


# ---------------------------------------------------------------- boards

def _still(clip: Path, t: float, height: int = 200):
    """One frame of the clip at `t` seconds, `height` px high."""
    from PIL import Image
    import numpy as np
    v = next(x for x in media.probe(clip)["streams"] if x["codec_type"] == "video")
    w = round(int(v["width"]) * height / int(v["height"]) / 2) * 2
    raw = subprocess.run([media.FFMPEG, "-v", "error", "-ss", f"{max(0.0, t):.3f}", "-i", str(clip), "-frames:v", "1",
                          "-vf", f"scale={w}:{height}", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                         capture_output=True).stdout
    if len(raw) < w * height * 3:
        return None
    return Image.fromarray(np.frombuffer(raw[:w * height * 3], np.uint8).reshape(height, w, 3).copy())


def _thumb(path: Path, height: int = 200):
    from PIL import Image
    with Image.open(path) as im:
        im = im.convert("RGB")
        return im.resize((max(1, round(im.width * height / im.height)), height))


def draw_rows(rows: list[tuple[str, list]], dst: Path, width: int = 1800) -> Path:
    """A board of titled rows of labelled images, each row wrapped onto as many lines as it needs."""
    from PIL import Image, ImageDraw, ImageFont
    font = ImageFont.truetype(str(stage.FONT), 22)
    layout = []                                  # (title or None, [(image, label, x)], row height)
    for title, items in rows:
        layout.append((title, [], 34))
        x, cell = 10, []
        for im, label in items:
            room = max(im.width, int(font.getlength(label)) + 8)
            if cell and x + room > width:
                layout.append((None, cell, max(i.height for i, *_ in cell) + 30))
                x, cell = 10, []
            cell.append((im, label, x))
            x += room + 12
        if cell:
            layout.append((None, cell, max(i.height for i, *_ in cell) + 30))
    board = Image.new("RGB", (width, sum(h for *_, h in layout) + 10), "#111")
    draw = ImageDraw.Draw(board)
    y = 6
    for title, cell, h in layout:
        if title is not None:
            draw.text((10, y + 4), title[:80], font=font, fill="#ffd84a")
        for im, label, x in cell:
            board.paste(im, (x, y))
            draw.text((x + 4, y + im.height + 2), label, font=font, fill="white")
        y += h
    dst.parent.mkdir(parents=True, exist_ok=True)
    board.save(dst, quality=88)
    return dst


def _continuity(p: Project, s: dict, shot: dict, clip: Path) -> list:
    """The frames and stills this take was given (relay frames, the old opening, drawn reference images), the end of the
    previous shot at the location, and this shot's own first and last moments: props, costumes and lasting changes
    side by side."""
    items = []
    for path in read(takes.refs_path(p, shot["id"]), {}).get("images", []):
        path = Path(path)
        if path.exists() and ("relay" in path.parts or path.name.endswith(".first.png")):
            items.append((_thumb(path), f"给的参考 {path.stem}"))
        elif path.exists() and ".still-" in path.name:      # the copy of a drawn reference image this take was given
            items.append((_thumb(path), f"给的参考图 {path.stem.split('.still-', 1)[1].split('.')[0]}"))
    prev = _previous_here(p, s, shot)
    if prev:
        other = p.path("clips", f"{prev}.mp4")
        im = _still(other, max(0.0, media.motion_stats(other)["end"] - 0.15))
        if im:
            items.append((im, f"上一镜 {prev} 结尾"))
    stats = media.motion_stats(clip)
    for t, label in ((stats["start"] + 0.08, "本镜开头"), (max(stats["start"], stats["end"] - 0.1), "本镜结尾")):
        im = _still(clip, t)
        if im:
            items.append((im, f"{label} {t:.2f}s"))
    return items


def _board(p, s, shot, sheets, samples, found, hints, clip: Path, dst: Path) -> None:
    """Character sheets beside the best face found for each of the shot's people, the faces that do not belong, the
    text found, the continuity frames, and 6 fps strips around the motion hints, so the suspect frames are seen
    large."""
    from PIL import Image
    names = _names(s)
    rows: list[tuple[str, list]] = []

    def crop(f, height=200):
        x, y, w, h = f["box"]
        image = samples[f["frame"]][1]
        pad = max(12, int(h * 0.35))
        piece = image[max(0, y - pad):y + h + pad, max(0, x - pad):x + w + pad][:, :, ::-1]
        im = Image.fromarray(piece.copy())
        scale = min(height / im.height, height * 3 / im.width)       # small text is enlarged to be read
        return im.resize((max(1, round(im.width * scale)), max(1, round(im.height * scale))))

    people = []
    for who in shot.get("cast", []):
        if who in sheets:
            with Image.open(sheets[who]) as im:
                sheet = im.convert("RGB")
                sheet.thumbnail((420, 200))
                people.append((sheet.copy(), f"{names.get(who, who)} 定妆照"))
            mine = [f for f in found if f["who"] == who]
            if mine:
                best = max(mine, key=lambda f: f["sim"])
                people.append((crop(best), f"{best['t']:.2f}s 认出 {best['sim']:.2f}"))
            elif samples:
                people.append((Image.new("RGB", (160, 200), "#333"), "没认出"))
    if people:
        rows.append(("本镜人物：定妆照 / 片中认出的脸", people))
    odd = [h for h in hints if h.get("face") and h["kind"] in ("extra", "twin", "stranger", "missing", "count")]
    if odd:
        rows.append(("要细看的脸", [(crop(h["face"]), f"{h['face']['t']:.2f}s {h['kind']} {h['face']['sim']:.2f}")
                                   for h in odd[:6]]))
    words = [h for h in hints if h["kind"] in ("subtitle", "text", "worn")]
    if words:
        words.sort(key=lambda h: ("subtitle", "text", "worn").index(h["kind"]))
        rows.append(("画面里的字（字幕、水印、乱码、身上的字）", [(crop(h["face"], 160), f"{h['face']['t']:.2f}s {h['kind']}")
                                                     for h in words[:6]]))
    try:
        frames = _continuity(p, s, shot, clip)
    except Exception:                    # a missing neighbour must not stop the board
        frames = []
    if frames:
        rows.append(("接戏：给这条的参考帧 / 同地点上一镜结尾 / 本镜开头和结尾", frames))
    rank = ("split", "still", "black", "freeze", "flash", "cut")
    chosen, seen = [], set()
    for h in sorted((h for h in hints if h["kind"] in rank), key=lambda h: (rank.index(h["kind"]), h["t"])):
        if h["kind"] not in seen or h["kind"] == "cut":
            chosen.append(h)
            seen.add(h["kind"])
    for h in sorted(chosen[:STRIPS], key=lambda h: h["t"]):
        strip = _strip(clip, max(0.0, h["t"] - 0.5), h["t"] + 0.5)
        if strip:
            rows.append((h["text"], strip))
    try:
        spots = sudden(clip)
    except Exception:                    # an aid: the take is still looked at without it
        spots = []
    for spot in spots:
        rows.append((f"查穿模 {spot['t']:.2f}s：这里变化最突然，看东西是不是从身上冒出来、互相穿过",
                     _strip(clip, max(0.0, spot["t"] - 0.4), spot["t"] + 0.2, fps=10, box=spot["box"])))
    if not rows:
        rows.append(("没有自动提示，按联系表和检查项看", []))
    draw_rows(rows, dst)


def _strip(clip: Path, a: float, b: float, fps: float = 6, width: int = 280, box=None):
    """Up to 6 frames of a stretch, whole or, with `box` (shares of the frame), the surroundings of that place."""
    from PIL import Image
    import numpy as np
    v = next(x for x in media.probe(clip)["streams"] if x["codec_type"] == "video")
    w, h = int(v["width"]), int(v["height"])
    cut = ""
    if box:
        side = min(w, h)                 # as wide as the picture allows: the cause is often beside the place
        x = min(max(0, (box[0] + box[2] / 2) * w - side / 2), w - side)
        y = min(max(0, (box[1] + box[3] / 2) * h - side / 2), h - side)
        cut, w, h = f"crop={int(side)}:{int(side)}:{int(x)}:{int(y)},", side, side
    th = round(h * width / w / 2) * 2
    raw = subprocess.run([media.FFMPEG, "-v", "error", "-ss", f"{a:.3f}", "-to", f"{b:.3f}", "-i", str(clip),
                          "-map", "0:v:0", "-vf", f"setpts=PTS-STARTPTS,fps={fps}:round=up,{cut}scale={width}:{th}",
                          "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True).stdout
    size = width * th * 3
    return [(Image.fromarray(np.frombuffer(raw[k * size:(k + 1) * size], np.uint8).reshape(th, width, 3).copy()),
             f"{a + k / fps:.2f}s") for k in range(len(raw) // size)][:6]


def people_board(p: Project, s: dict, records: dict[str, dict]) -> Path | None:
    """review/people.jpg: one row per person, their character sheet and then their face and costume as found in
    each shot (the best-matching sample), so a changed face, hairstyle or costume between shots stands out."""
    names = _names(s)
    sheets = _sheets(p, s)
    order = [x["id"] for x in s["shots"]]
    rows = []
    for who in [c["id"] for c in s.get("cast", [])]:
        cells = []
        if who in sheets:
            cells.append((_thumb(sheets[who], 240), f"{names[who]} 定妆照"))
        for sid in order:
            seen = (records.get(sid) or {}).get("people", {}).get(who)
            if not seen or "box" not in seen:
                continue
            clip = p.path("clips", f"{sid}.mp4")
            full = _still(clip, seen["t"], height=720) if clip.exists() else None
            if full is None:
                continue
            x, y, w, h = seen["box"]
            k = 720 / faces.frame_size(clip)[1]           # the box was found on a frame of this size
            box = (max(0, int((x - 0.9 * w) * k)), max(0, int((y - 0.5 * h) * k)),
                   min(full.width, int((x + 1.9 * w) * k)), min(full.height, int((y + 3.6 * h) * k)))
            piece = full.crop(box)
            piece = piece.resize((max(1, round(piece.width * 240 / piece.height)), 240))
            cells.append((piece, f"{sid} {seen['best']:.2f}"))
        if len(cells) > 1:
            rows.append((names.get(who, who), cells))
    return draw_rows([(f"{title}：每镜认出的脸和衣着（对照定妆照和前后镜头）", cells) for title, cells in rows],
                     p.path("review", "people.jpg"), width=2400) if rows else None


def places_board(p: Project, s: dict) -> Path | None:
    """review/places.jpg: for each location its plate and masters, then the middle of every shot there; for each prop
    of the script its image and the shots it is in. A place, a light, a door or a prop that changes between shots
    stands out."""
    from boomer.drama import stills
    clips = {x["id"]: p.path("clips", f"{x['id']}.mp4") for x in s["shots"]}
    height = 200 if p.brief["aspect"] == "16:9" else 320

    def middles(shots: list[dict]) -> list:
        out = []
        for x in shots:
            if not clips[x["id"]].exists():
                continue
            stats = media.motion_stats(clips[x["id"]])
            im = _still(clips[x["id"]], (stats["start"] + stats["end"]) / 2, height)
            if im:
                out.append((im, x["id"]))
        return out

    drawn = stills.entries(s)
    rows = []
    for loc in s.get("locations", []):
        frames = middles([x for x in s["shots"] if x.get("location") == loc["id"]])
        images = [(_thumb(stills.path(p, e["id"]), height), stills.KINDS[e["kind"]]) for e in drawn
                  if e["location"] == loc["id"] and e["kind"] in ("plate", "master", "stage")
                  and stills.path(p, e["id"]).exists()]
        if frames:
            rows.append((f"{loc['id']}：场地、陈设、光线和天气前后是否同一个地方", images + frames))
    for prop in s.get("props", []):
        frames = middles([x for x in s["shots"] if prop["id"] in x.get("props", [])])
        image = stills.prop_image(p, prop)
        if frames:
            rows.append((f"{prop.get('name') or prop['id']}：样式、颜色和新旧是否前后一样",
                         ([(_thumb(image, height), "道具图")] if image.exists() else []) + frames))
    return draw_rows(rows, p.path("review", "places.jpg"), width=2400) if rows else None


def scale_board(p: Project, s: dict) -> Path | None:
    """review/scale.jpg: for each prop with a size, its picture, the drawn images it is in, then the opening, the middle
    and the end of every shot with it, in the film's order. The same thing larger or smaller than in the shot before
    stands out."""
    from boomer.drama import stills
    height = 260 if p.brief["aspect"] == "16:9" else 420
    rows = []
    for prop in s.get("props", []):
        shots = [x for x in s["shots"] if prop in creative.sized_props(s, x) and p.path("clips", f"{x['id']}.mp4").exists()]
        if not shots:
            continue
        cells = [(_thumb(image, height), "道具图")] if (image := stills.prop_image(p, prop)).exists() else []
        cells += [(_thumb(stills.path(p, e["id"]), height), e["id"]) for e in stills.entries(s)
                  if e["kind"] in ("master", "stage", "key") and prop["id"] in e["props"] and stills.path(p, e["id"]).exists()]
        for x in shots:
            clip = p.path("clips", f"{x['id']}.mp4")
            stats = media.motion_stats(clip)
            a, b = stats["start"], max(stats["start"], stats["end"] - 0.15)
            for t, label in ((a, "开头"), ((a + b) / 2, "中间"), (b, "结尾")):
                im = _still(clip, t, height)
                if im:
                    cells.append((im, f"{x['id']} {label}"))
        rows.append((f"{prop['name']}：{prop['size']}。每镜拿旁边的人当尺子，和前一格比是不是一样大", cells))
    return draw_rows(rows, p.path("review", "scale.jpg"), width=2400) if rows else None


def film_board(p: Project, s: dict) -> Path | None:
    """review/film.jpg: the opening and the end of every shot there is, in the film's order, a row for each stay at a
    place, labelled with who should be in frame. Someone who drops out of a scene stands out before anything is cut."""
    names = _names(s)
    height = 200 if p.brief["aspect"] == "16:9" else 320
    rows: list[tuple[str, list]] = []
    place = object()
    for x in s["shots"]:
        clip = p.path("clips", f"{x['id']}.mp4")
        if x.get("location") != place:
            place = x.get("location")
            rows.append((f"{place or '（没写地点）'}：按成片顺序数人，看谁该在却不见了，动作和东西接不接得上", []))
        if not clip.exists():
            continue
        stats = media.motion_stats(clip)
        who = "、".join(names.get(w, w) for w in x.get("cast") or []) or "无主要人物"
        away = "、".join(names.get(w, w) for w in creative.left_out(s, x))
        for t, label in ((stats["start"], f"{x['id']} {who}"),
                         (max(stats["start"], stats["end"] - 0.15), "结尾" + (f"，没写 {away}" if away else ""))):
            im = _still(clip, t, height)
            if im:
                rows[-1][1].append((im, label))
    rows = [r for r in rows if r[1]]
    return draw_rows(rows, p.path("review", "film.jpg"), width=2400) if rows else None


def across(s: dict, records: dict[str, dict]) -> list[str]:
    """A person whose face in one shot is far from their face in the location's other shots (4+ samples each)."""
    import numpy as np
    names = _names(s)
    where = {x["id"]: x.get("location") for x in s["shots"]}
    out = []
    for who in [c["id"] for c in s.get("cast", [])]:
        seen = {sid: rec["people"][who] for sid, rec in records.items()
                if who in (rec or {}).get("people", {}) and rec["people"][who].get("count", 0) >= 4
                and rec["people"][who].get("feature")}
        for sid, row in seen.items():
            others = [np.array(o["feature"]) for k, o in seen.items() if k != sid and where.get(k) == where.get(sid)]
            if len(others) < 2:
                continue
            mean = float(np.mean([np.array(row["feature"]) @ o for o in others]))
            if mean < DRIFT:
                out.append(f"{sid}: {names.get(who, who)}的脸和同一地点其他镜头不太像（{mean:.2f}）：看是不是换了长相、发型")
    return out


def report(p: Project, s: dict, shot: dict, rec: dict) -> dict:
    sid = shot["id"]
    sheet = p.path("clips", f"{sid}.sheet.jpg")
    rows = [f"{sid} · {rec.get('seconds', 0):.2f}s · {status(rec)} · 联系表 {sheet if sheet.exists() else '（未生成）'}"
            f" · 细看 {p.path(rec['board'])}"]
    rows += [f"  {line}" for line in checklist(s, shot)]
    hints = rec.get("hints", [])
    rows.append("  自动提示：" + ("无" if not hints else ""))
    rows += [f"    - {h['text']}" for h in hints]
    if rec.get("picture_issues"):
        rows.append("  已记录：" + "；".join(rec["picture_issues"]))
    print("\n".join(rows), flush=True)
    return {"id": sid, "status": status(rec), "hints": hints}


def run(p: Project, ids: list[str] | None = None, force: bool = False) -> list[dict]:
    """Prepare (or reuse) and print the picture review of the takes (all that exist, or `ids`); this is what lets
    `note` record a picture verdict for them."""
    s = p.script()
    shots = {x["id"]: x for x in s["shots"]}
    unknown = [i for i in ids or [] if i not in shots]
    if unknown:
        raise ValueError(f"unknown shots: {', '.join(unknown)}")
    ids = ids or [i for i in shots if p.path("clips", f"{i}.mp4").exists()]
    out, records = [], {}
    for sid in ids:
        if not p.path("clips", f"{sid}.mp4").exists():
            raise FileNotFoundError(f"{sid}: no clip yet")
        dialogue.prepare(p, shots[sid])            # the 2 fps contact sheet (kept while the take is unchanged)
        rec = prepare(p, shots[sid], force=force)
        if rec.get("shown") != rec["source"]:
            rec = dict(rec, shown=rec["source"])
            write(record_path(p, sid), rec)
        records[sid] = rec
        out.append(report(p, s, shots[sid], rec))
    others = {sid: read(record_path(p, sid), {}) for sid in shots if sid not in records}
    everyone = {**{k: v for k, v in others.items() if v}, **records}
    drift = [line for line in across(s, everyone) if line.split(":")[0] in records]
    if drift:
        print("跨镜对照：\n" + "\n".join(f"  - {line}" for line in drift), flush=True)
    board = people_board(p, s, everyone) if len(everyone) > 1 else None
    if board:
        print(f"人物对照：{board}（每个人在各镜的脸和衣着，对照定妆照看换脸、换发型、换衣服）", flush=True)
    board = places_board(p, s) if len(everyone) > 1 else None
    if board:
        print(f"场景对照：{board}（每个地点和每件道具在各镜里的样子，看陈设、光线、道具有没有变）", flush=True)
    board = scale_board(p, s)
    if board:
        print(f"大小对照：{board}（写了 size 的东西在各镜的开头、中间和结尾：拿旁边的人当尺子，逐格和前一镜比）", flush=True)
    board = film_board(p, s) if len(everyone) > 1 else None
    if board:
        print(f"整片对照：{board}（按成片顺序每镜的开头和结尾，标着该入画的人：先数人，再看前后接不接得上）", flush=True)
    print("逐镜打开联系表和细看图，对照检查项和自动提示判断（提示只是线索，以画面为准），用 note 记录 picture_ok / picture_issues。",
          flush=True)
    return out


def checked(p: Project, sid: str, update: dict, batch: dict | None = None) -> dict:
    """The take's look record with the verdict applied, or ValueError if `look` has not shown this take or the
    verdict is malformed. `batch` holds the verdicts recorded together with it ({shot: update}). Nothing is written."""
    clip = p.path("clips", f"{sid}.mp4")
    rec = read(record_path(p, sid), {})
    if not clip.exists() or rec.get("source") != version(clip) or rec.get("shown") != rec.get("source"):
        raise ValueError(f"{sid}: 这一版片段还没看过（或已换片），先运行 look {p.name} --shots {sid}")
    issues = update.get("picture_issues", [])
    if not isinstance(issues, list) or not all(isinstance(i, str) and i.strip() for i in issues):
        raise ValueError(f"{sid}: picture_issues must be a list of what is wrong, in words")
    if "picture_ok" in update and not isinstance(update["picture_ok"], bool):
        raise ValueError(f"{sid}: picture_ok must be true or false")
    if update.get("picture_ok") is True and issues:
        raise ValueError(f"{sid}: picture_ok true with picture_issues; drop one")
    if update.get("picture_ok") is False and not issues:
        raise ValueError(f"{sid}: picture_ok false needs picture_issues (what is wrong, in words)")
    _count(p, sid, update)
    _scale(p, sid, update, batch or {})
    _touch(p, sid, update)
    return {**rec, **update}


def _touch(p: Project, sid: str, update: dict) -> None:
    """A shot with people passes only with `touch`: what they touch or stand against and which is in front, in words,
    so that things passing through each other are looked for and not ticked off with the rest."""
    touch = update.get("touch")
    if touch is not None and not (isinstance(touch, list) and touch and all(isinstance(t, str) and t.strip() for t in touch)):
        raise ValueError(f"{sid}: touch is a list of what touches or covers what, in words")
    shot = next((x for x in p.script()["shots"] if x["id"] == sid), {})
    if update.get("picture_ok") is True and shot.get("cast") and touch is None:
        raise ValueError(f"{sid}: 还没写穿模检查。看联系表和细看图里“查穿模”几行，用 touch 逐条写谁碰着、挡着什么，谁在前，"
                         "从头到尾有没有变，例如 {\"touch\": [\"双手握在阀门外圈\", \"铜管在他身前，从开头就在\"]}；"
                         "有东西冒出来或互相穿过，写进 picture_issues")


def _scale(p: Project, sid: str, update: dict, batch: dict) -> None:
    """A shot of people with a sized prop passes only with `scale`: the metres the whole thing (standing, laid out)
    comes to in this shot measured against the people beside it, or null where nothing in the picture tells. The
    values of the film's passed shots must agree."""
    s = p.script()
    shot = next((x for x in s["shots"] if x["id"] == sid), {})
    sized = {x["id"]: x for x in creative.sized_props(s, shot)}
    scale = update.get("scale")
    if scale is not None and not (isinstance(scale, dict) and set(scale) <= set(sized) and all(
            v is None or isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 for v in scale.values())):
        raise ValueError(f"{sid}: scale gives metres (or null) for the shot's sized props "
                         f"({', '.join(sized) or 'it has none'})")
    if update.get("picture_ok") is not True or not sized or not shot.get("cast"):
        return
    lost = [i for i in sized if i not in (scale or {})]
    if lost:
        example = json.dumps({i: 1.5 for i in lost})
        raise ValueError(f"{sid}: 这一镜有{'、'.join(sized[i]['name'] for i in lost)}。打开 review/scale.jpg，拿旁边的人（约 1.7 米）"
                         f"当尺子量它整件多大，用 scale 写量出的米数，例如 {{\"scale\": {example}}}；画面里没有能比的写 null")
    for i, value in scale.items():
        others = {}
        for x in s["shots"]:
            rec = batch.get(x["id"]) if x["id"] in batch else read(record_path(p, x["id"]), {})
            clip = p.path("clips", f"{x['id']}.mp4")
            if x["id"] == sid or not isinstance(rec, dict) or rec.get("picture_ok") is not True or not clip.exists() \
                    or x["id"] not in batch and rec.get("source") != version(clip):
                continue
            if (rec.get("scale") or {}).get(i):
                others[x["id"]] = rec["scale"][i]
        off = [f"{k} {v:g} 米" for k, v in others.items() if value and max(v / value, value / v) > SCALE_DRIFT]
        if off:
            raise ValueError(f"{sid}: {sized[i]['name']}在这镜量出 {value:g} 米，{'、'.join(off)}：同一件东西大小变了，"
                             f"对照 size（{sized[i]['size']}）把不对的那镜写进 picture_issues")


def _count(p: Project, sid: str, update: dict) -> None:
    """A shot of several people (or with someone at the place whom its cast leaves out) passes only with `seen`, the
    cast ids counted in the picture, and only when nobody of its cast is missing from it."""
    s = p.script()
    shot = next((x for x in s["shots"] if x["id"] == sid), {})
    names, cast, away = _names(s), shot.get("cast") or [], creative.left_out(s, shot)
    seen = update.get("seen")
    if seen is not None and not (isinstance(seen, list) and all(isinstance(w, str) and w in names for w in seen)):
        raise ValueError(f"{sid}: seen lists the cast ids seen in the shot ({', '.join(names) or 'the script has no cast'})")
    if update.get("picture_ok") is not True:
        return
    if seen is None:
        if len(cast) > 1 or away:
            ids = json.dumps(cast, ensure_ascii=False)
            raise ValueError(f"{sid}: 这一镜该有 {'、'.join(names.get(w, w) for w in cast)}"
                             + (f"，{'、'.join(names[w] for w in away)}在场但没写进 cast" if away else "")
                             + f"。在画面里数过人，用 seen 写下看到的角色 ID，例如 {{\"picture_ok\": true, \"seen\": {ids}}}")
        return
    lost = [names.get(w, w) for w in cast if w not in seen]
    extra = [names[w] for w in seen if w not in cast and w not in away]
    if lost or extra:
        raise ValueError(f"{sid}: " + "；".join(([f"没看到{'、'.join(lost)}"] if lost else [])
                                               + ([f"多出{'、'.join(extra)}"] if extra else []))
                         + "，和脚本的 cast 对不上，不能记成没问题：写进 picture_issues，或改正脚本")


def note(p: Project, sid: str, update: dict, batch: dict | None = None) -> dict:
    """Record the picture verdict of the current take (picture_ok, picture_issues)."""
    rec = checked(p, sid, update, batch)
    write(record_path(p, sid), rec)
    return rec
