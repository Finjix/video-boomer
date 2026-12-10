"""The script's mechanical checks, and the material the main agent writes the creative stages from.

The main agent does every creative stage itself: it watches the sample (frame sheets), looks at the asset images,
writes analysis/*.json, concepts.md and script.json by docs/drama-script-spec.md, and re-frames aspect variants.
Gemini only transcribes audio (here the sample's dialogue; the clips and the final cut in render and review).
"""
from __future__ import annotations

import json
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
    problems += story_problems(s)
    problems += plain_problems(shots)
    problems += staging_problems(s)
    problems += quote_problems(shots)
    from boomer.drama import render          # render imports this module
    problems += render.group_problems(s)
    try:
        problems += screen_text_problems(s, render.clip_groups(s))
    except KeyError:                         # a clip_groups entry names an unknown shot (reported above)
        pass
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
        for field in ("video_prompt", "acting", "must_show"):
            text = x.get(field, "")
            for m in QUOTED.finditer(text):
                said = spoken(m.group(1))
                if not said or any(said in line for line in lines) or any(w in text[max(0, m.start() - 8):m.start()]
                                                                         for w in SCREEN_WORDS):
                    continue
                problems.append(f"{x['id']}: {field} quotes “{m.group(1)}”, which is not in its dialogue -- an old "
                                f"line? Magi speaks quoted lines (ignore if it is screen text)")
    return problems


def _ids(value) -> list[str]:
    return [value] if isinstance(value, str) else list(value or [])


def story_problems(s: dict) -> list[str]:
    """The plain story the shots are cut from, what the viewer must know (and where they learn it), one name per
    thing, and every shot's 因为…所以… link. Without them the logic is only ever checked shot by shot, by the author
    who already knows the story."""
    problems, shots = [], s.get("shots", [])
    order = {x.get("id"): k for k, x in enumerate(shots)}
    story = s.get("story")
    beats = ([str(x) for x in story if str(x).strip()] if isinstance(story, list)
             else [x for x in re.split(r"[。！？\n]", str(story or "")) if x.strip()])
    if len(beats) < 3:
        problems.append("no story (or under 3 sentences; aim for 5-8): write the plain story first, one sentence per "
                        "beat of the direction, so it holds together without the pictures")
    know = s.get("must_know")
    if not know:
        problems.append("no must_know: list what the viewer must know to follow the film (e.g. the situation and its "
                        "rule, who is who to whom, where the trouble comes from) and the shot that tells each")
    elif not isinstance(know, list) or not all(isinstance(x, dict) for x in know):
        problems.append('must_know must be a list of {"fact", "shot", "by", "words", "used_by"} objects')
        know = []
    for k, item in enumerate(know or [], 1):
        fact, sid, by = item.get("fact", f"must_know {k}"), item.get("shot"), item.get("by", "line")
        if sid not in order:
            problems.append(f"must_know “{fact}”: shot {sid!r} not in the script")
            continue
        used = _ids(item.get("used_by"))
        unknown = [u for u in used if u not in order]
        if unknown:
            problems.append(f"must_know “{fact}”: used_by names unknown shots {', '.join(map(str, unknown))}")
        late = [u for u in used if u in order and order[u] < order[sid]]
        if late:
            problems.append(f"must_know “{fact}”: told in {sid}, but {', '.join(late)} already needs it -- tell it earlier")
        if by not in ("line", "picture", "both"):
            problems.append(f"must_know “{fact}”: by {by!r}; use line, picture or both")
        elif by in ("line", "both"):
            said = spoken("".join(d.get("line", "") for d in shots[order[sid]].get("dialogue", [])))
            words = str(item.get("words") or "")
            if not words:
                problems.append(f"must_know “{fact}”: by {by} but no words (what the line says)")
            elif spoken(words) not in said:
                problems.append(f"must_know “{fact}”: {sid}'s lines do not say “{words}”")
    terms = s.get("terms") or {}
    if not isinstance(terms, dict):
        problems.append('terms must be {"the name used": ["names not to use"]}')
        terms = {}
    for name, aliases in terms.items():
        for x in shots:
            for d in x.get("dialogue", []):
                raw = d.get("line", "")
                rest = raw.replace(name, "")             # an alias inside the name itself is the name
                hit = [a for a in _ids(aliases) if a and a in (raw if name in a else rest)]
                if hit:
                    problems.append(f"{x['id']}: “{raw}” calls {name} {'/'.join(hit)}: one name per thing (terms)")
    missing = [x.get("id") for x in shots if not x.get("logic")]
    if missing:
        problems.append(f"{len(missing)} shots without logic ({', '.join(map(str, missing))}): 因为…所以… -- what "
                        f"causes this shot, and where the viewer saw or heard that cause")
    return problems


# Literary function words a 12-year-old stumbles on when hearing a line once (idioms, puns and memes need a reader,
# so the blind read catches those)
LITERARY = ("岂", "乃", "亦", "矣", "焉", "毋", "勿", "尚未", "何以", "倘若", "甚是", "颇为", "莫非", "犹如", "宛如",
            "抑或", "未曾", "之所以")


def plain_problems(shots: list[dict]) -> list[str]:
    """Lines heard once must be plain: no Latin letters (English, abbreviations: viewers and Magi both stumble), no
    written-style words, and not three scraps in a row (“够了” “升级” “快”: who, what, of what?)."""
    problems, scraps = [], []
    for x in shots:
        for d in x.get("dialogue", []):
            line = d.get("line", "")
            if re.search(r"[A-Za-z]", line):
                problems.append(f"{x['id']}: line has Latin letters “{line}”: say it in plain Chinese (a 12-year-old "
                                f"hears it once; Magi misreads letters)")
            hit = [w for w in LITERARY if w in line]
            if hit:
                problems.append(f"{x['id']}: written-style wording {'/'.join(hit)} in “{line}”: say it the way people "
                                f"talk")
            pieces = [q for q in re.split(r"[，。！？、；：,.!?;:~…\s]+", line) if spoken(q)]
            if pieces and all(len(spoken(q)) <= 3 for q in pieces):
                scraps.append((x["id"], line))
                if len(scraps) == 3:
                    problems.append(f"{scraps[0][0]}-{x['id']}: three scrap lines in a row ("
                                    + " / ".join(l for _, l in scraps) + "): say who or what, and what happened")
            else:
                scraps = []
    return problems


KF_QUOTED = re.compile(r"(?<!\w)'([^'\n]{2,40})'(?!\w)")     # English keyframe prompts quote screen text '...'


def screen_texts(x: dict) -> list[str]:
    """Text a shot asks to be drawn on a screen, panel, sign or body: Chinese or digits quoted in the English
    keyframe prompt, and quotes in the video prompt / must_show next to a screen word (显示/面板/牌…, 写…, …字)."""
    texts = [m.group(1) for q in (QUOTED, KF_QUOTED) for m in q.finditer(x.get("keyframe_prompt", ""))
             if re.search(r"[\u4e00-\u9fff\d]", m.group(1))]
    for field in ("video_prompt", "must_show"):
        text = x.get(field, "")
        texts += [m.group(1) for m in QUOTED.finditer(text)
                  if any(w in text[max(0, m.start() - 8):m.start()] for w in SCREEN_WORDS)
                  or "写" in text[max(0, m.start() - 4):m.start()] or "字" in text[m.end():m.end() + 6]]
    said = [spoken(d.get("line", "")) for d in x.get("dialogue", [])]
    return list(dict.fromkeys(q for q in texts if spoken(q) and not any(spoken(q) in l for l in said if l)))


def screen_text_problems(s: dict, groups: list[dict]) -> list[str]:
    """Screen or sign text that carries the plot must be drawn on a keyframe: inside a clip group only the first shot
    has one, and Magi paints the later shots' text itself, often garbled or with the wrong number."""
    problems = []
    for g in groups:
        for x in g["shots"][1:]:
            texts = screen_texts(x)
            if texts:
                problems.append(f"{x['id']}: screen text “{texts[0]}” mid clip group {g['id']} has no first frame of "
                                f"its own, so Magi draws it (often garbled): start a group with this shot or make it solo")
    return problems


BLIND_SCRIPT = """# 盲读材料（给不带上下文的子代理）

你是第一次在手机上刷到这条短视频的普通观众，理解水平按 12 岁小孩算。你只知道一件事：这是冰雪末日生存经营游戏《无尽冬日》的真人短剧广告。
下面按时间顺序写了每个镜头画面里看得到的东西和听到的台词，这就是观众能得到的全部信息。只读这个文件，不要打开项目里的任何其他文件。
“画面”是写给拍摄的人看的：里面写到的身份（谁是什么人、谁和谁什么关系）、前情、心思和拍摄要求，只有画面里看得出来、或者台词里说出来的才算你知道；看不出来的，就当不知道，写进疑问。

请回答（用中文，诚实，不要替片子圆）：
1. 用 3–6 句大白话复述故事：谁、想要什么、遇到什么麻烦、做了什么、结果怎样。
2. 逐镜一句：这里发生了什么、为什么会这样；答不上来就写“不知道为什么”。
3. 让你疑惑的地方，写镜头号：这是谁、和谁什么关系、为什么这样、刚才怎么了、东西从哪来的、前后对不上、和后面有什么关系。
4. 12 岁小孩听不懂或要想一下才懂的台词，写原因（成语、书面语、谐音、网络梗、反话、省略太多、指代不清、术语、数字不知道指什么）。
5. 看懂程度 1–5 分（5 = 每一步都知道为什么）。
"""


def _unnamed(s: dict):
    """A function that writes each character's look in place of their name (longest names first; looks that
    contain a name are protected), so the blind reader is not told who anyone is."""
    cast = [c for c in s.get("cast", []) if c.get("name")]
    looks = {c["name"]: c.get("look_zh") or "某人" for c in cast}

    def swap(text: str) -> str:
        keep = {f"\x00{k}\x00": look for k, look in enumerate(dict.fromkeys(looks.values()))}
        for mark, look in keep.items():
            text = text.replace(look, mark)
        for name in sorted(looks, key=len, reverse=True):
            text = text.replace(name, next(m for m, l in keep.items() if l == looks[name]))
        for mark, look in keep.items():
            text = text.replace(mark, look)
        return text
    return swap


def viewer_shots(s: dict) -> list[dict]:
    """Per shot what a first-time viewer gets: the action on screen (must_show first, then video_prompt, names
    swapped for looks) and the lines with their speakers by look."""
    swap = _unnamed(s)
    looks = {c["id"]: c.get("look_zh") or "某人" for c in s.get("cast", [])}
    out = []
    for x in s.get("shots", []):
        action = (str(x["must_show"]).rstrip("。") + "。" if x.get("must_show") else "") + x.get("video_prompt", "")
        lines = [(looks.get(d.get("who"), "群演" if d.get("who") == "extra" else "某人"), d.get("line", ""))
                 for d in x.get("dialogue", [])]
        out.append({"id": x.get("id"), "seconds": float(x.get("seconds", 0)), "shot": swap(x.get("shot", "")),
                    "action": swap(action), "lines": lines})
    return out


def viewer_version(s: dict) -> str:
    """The blind read is recorded against this: the cover text, and per shot its action and lines. Timing and shot
    sizes are left out, so pacing tweaks do not call for a new read."""
    import hashlib
    c = s.get("cover", {})
    parts = [c.get("title", ""), c.get("subtitle", "")]
    parts += [json.dumps([x["id"], x["action"], x["lines"]], ensure_ascii=False) for x in viewer_shots(s)]
    return hashlib.sha1("\n".join(map(str, parts)).encode("utf-8")).hexdigest()[:8]


def viewer_markdown(p: Project, s: dict) -> str:
    """review/viewer.md: what a first-time viewer gets from the script -- the cover, then per shot its time, size,
    the action on screen and the lines, everyone named by their looks. No title, logline, beats, personas, names,
    story, must_know or logic: a fresh reader who retells the film from this alone shows where the story does not
    come across. Its first line carries the version the blind read is recorded against (blind_problem)."""
    c = s.get("cover", {})
    out = [f"<!-- viewer {viewer_version(s)} -->", BLIND_SCRIPT,
           f"封面（成片第一帧）：大字「{c.get('title', '')}」" + (f"，小字「{c['subtitle']}」" if c.get("subtitle") else ""), ""]
    t = 0.0
    for x in viewer_shots(s):
        out.append(f"## {x['id']}（{t:.1f}–{t + x['seconds']:.1f} 秒，{x['shot']}）")
        out.append(f"画面：{x['action']}")
        out += [f"- {who}：“{line}”" for who, line in x["lines"]] or ["- （无台词）"]
        out.append("")
        t += x["seconds"]
    return "\n".join(out)


BLIND_RECORD = "review/blind_script.md"
SECTION = re.compile(r"^#{2,3}\s*viewer\s+([0-9a-f]{8})\b.*$", re.M)
VERDICT_LINE = re.compile(r"^[\s>*_-]*结论\s*[：:]\s*(.*)$", re.M)


def blind_sections(p: Project) -> dict[str, str]:
    """{version: verdict} from review/blind_script.md: one '## viewer <version>' section per blind read; its last
    结论 line is its verdict, '通过' when it passed."""
    path = p.path(*BLIND_RECORD.split("/"))
    text = path.read_text(encoding="utf-8-sig") if path.exists() else ""
    marks = list(SECTION.finditer(text))
    out = {}
    for k, m in enumerate(marks):
        part = text[m.end():marks[k + 1].start() if k + 1 < len(marks) else len(text)]
        said = [re.sub(r"[*_`。.!！\s]+", "", v) for v in VERDICT_LINE.findall(part)]
        out[m.group(1)] = said[-1] if said else ""
    return out


def blind_problem(p: Project, strict: bool = True) -> str | None:
    """Why generation may not start: no blind read passed the current script (strict: images), or none ever did
    before anything was generated (the other generation commands; once keyframes or clips exist, a missing or stale
    pass only warns, so re-shoots and old projects are not blocked). An aspect variant tells its source's story, so
    the source's pass of the version the variant was copied from counts while the story is unchanged."""
    s = p.script()
    version = viewer_version(s)
    note = ""
    if p.brief.get("variant_of") and p.path("source_script.json").exists() and not variant_problems(p):
        src = Project(p.brief["variant_of"])
        if src.path("brief.json").exists():
            if blind_sections(src).get(viewer_version(read(p.path("source_script.json")))) == "通过":
                return None
            note = f" (its source {src.name} has no pass for the version it was copied from)"
        else:
            note = f" (its source {p.brief['variant_of']} was not found)"
    done = blind_sections(p)
    if done.get(version) == "通过":
        return None
    how = (f"run check, have a fresh subagent (no context) read review/viewer.md and answer it, then record its "
           f"answers and your decision on each point under '## viewer {version}' in {BLIND_RECORD}, ending with "
           f"'结论：通过' or '结论：不通过'; any change to the script makes a new version that needs a new read "
           f"(SKILL step 4)")
    found = (f"; {BLIND_RECORD} has " + ", ".join(f"{v}: {r or 'no 结论 line'}" for v, r in done.items())) if done else ""
    started = any(p.path("clips").glob("*.mp4")) or any(p.path("keyframes").glob("*.png"))
    if not strict and (started or "通过" in done.values()):
        print(f"warning: {p.name}: no blind read passed for the current script (viewer {version}){note}{found}; if the "
              f"story, lines or on-screen action changed, have a fresh subagent read review/viewer.md again")
        return None
    return f"{p.name}: no blind read passed for the current script (viewer {version}){note}{found}: {how}"


SIZES = ("大远景", "中全景", "中近景", "大特写", "远景", "全景", "中景", "近景", "特写")
MOVES = {"推": "推", "拉": "拉", "摇": "摇", "移": "移", "跟": "跟", "升": "升", "降": "升", "手持": "手持", "环绕": "环绕", "甩": "摇"}


def shot_size(shot: dict) -> str:
    text = shot.get("shot", "")
    return next((k for k in SIZES if k in text), "?")


def camera_moves(shot: dict) -> set:
    text = shot.get("camera", "")
    return {v for k, v in MOVES.items() if k in text}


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
    story = s.get("story")
    story = story if isinstance(story, list) else [story] if story else []
    rows = [f"# {s.get('title')}（{s.get('total_seconds')}s）", s.get("logline", ""), "",
            "**故事**：", *[f"{k}. {x}" for k, x in enumerate(story, 1)], "",
            "**观众必知**：", *[f"- {x.get('fact')}（{x.get('shot')}，{x.get('by', 'line')}" + (f"：“{x['words']}”" if x.get("words") else "")
                                 + (f"；{'/'.join(x['used_by'])} 要用" if x.get("used_by") else "") + "）" for x in s.get("must_know") or []], "",
            "**叫法**：" + ("；".join(f"{k}（不叫{'/'.join(v)}）" for k, v in (s.get("terms") or {}).items()) or "—"), "",
            "| 镜 | 秒 | 节拍 | 逻辑 | 景别/运镜 | 画面 | 台词 | 生成 | 配乐 |", "|---|---|---|---|---|---|---|---|---|"]
    for sh in s.get("shots", []):
        lines = " / ".join(f"{d.get('who')}：{d.get('line')}" for d in sh.get("dialogue", []))
        logic = sh.get("logic", "") + (f"；必须拍到：{sh['must_show']}" if sh.get("must_show") else "")
        rows.append(f"| {sh.get('id')} | {sh.get('seconds')} | {sh.get('beat')} | {logic.replace('|', '/')} | "
                    f"{sh.get('shot')}/{sh.get('camera')} | {sh.get('video_prompt', '').replace('|', '/')} | {lines} | "
                    f"{sh.get('mode', 'frames')} {sh.get('gen_seconds')}s | {sh.get('music')} |")
    c = s.get("cover", {})
    rows += ["", f"**封面**：{c.get('title')} / {c.get('subtitle')}", "", f"**自检**：{s.get('review_notes')}"]
    return "\n".join(rows)
