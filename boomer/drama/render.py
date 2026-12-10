"""Generation stages: location plates, staging masters and keyframes (Codex image_gen), the cover, Magi-2 clips, and clip QA (a contact
sheet for the main agent to look at, and a Gemini transcript of the clip's audio).

Every Magi submission's generation id is written to state.json before waiting, so a rerun resumes the wait instead
of paying for a new generation (also a rerun of a `--force` command: force only replaces a generation that already
finished). Work runs in parallel threads and streams: a keyframe starts as soon as its plate and master exist, and a clip's QA
as soon as its group is split. Existing outputs are skipped unless forced.
"""
from __future__ import annotations

import concurrent.futures as cf
import hashlib
import math
import threading
import time
import traceback
from pathlib import Path

from lumos_api import lumos, net

from boomer import codex_image, gemini
from boomer.drama import creative, media
from boomer.drama.project import Project, cache_dir, write

NO_TEXT = "No subtitles, no captions, no watermark, no logo, no extra text anywhere except text explicitly requested above."
# 9:16: subtitles sit at y~1530-1610 and the warning banner at y~1818-1894 of 1920, so faces and key props stay in the
# middle band (vertical films are also framed this way in their prompts; see the skill's 竖版 notes)
VERTICAL_SAFE = ("Vertical 9:16 frame: all faces sit in the middle band of the frame; keep the top 15% and the bottom "
                 "quarter free of faces and key props (subtitles and a banner go there).")


def _log(msg: str) -> None:
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def _image_aspect(p: Project) -> str:
    return p.brief["aspect"]


def _fingerprint(*parts) -> str:
    return hashlib.sha1("\n".join(str(x) for x in parts).encode("utf-8")).hexdigest()[:16]


def _content(path: Path) -> str:
    """A file's content hash: a redrawn keyframe changes the fingerprint, a touched or re-extracted identical one not."""
    return hashlib.sha1(Path(path).read_bytes()).hexdigest()[:16]


def _wait_download(p: Project, key: str, submit, dst: Path, suffix: str, timeout: float = 3600, retries: int = 1,
                   fingerprint: str | None = None, reroll: bool = False) -> Path:
    """Submit once (or reuse the stored id), wait, download to dst; a failed generation is resubmitted `retries` times.
    A stored id is reused only for the same `fingerprint` (prompt + references), so an edited shot is never
    answered with its old generation. `reroll` (a forced rerun) replaces a stored generation only once it has
    finished: one still running was submitted by an interrupted forced run, and is waited for instead of paid twice."""
    stored = p.state().get(key) or {}
    if (reroll and stored.get("done")) or (
            fingerprint and stored.get("generation_id") and stored.get("fingerprint") != fingerprint):
        p.remember(key, None)
    for attempt in range(retries + 1):
        try:
            return _wait_download_once(p, key, submit, dst, suffix, timeout, fingerprint)
        except lumos.GenerationFailed as error:
            p.remember(key, None)
            if attempt == retries:
                raise
            _log(f"{key}: {str(error)[:160]} -- resubmitting")


def _wait_download_once(p: Project, key: str, submit, dst: Path, suffix: str, timeout: float,
                        fingerprint: str | None = None) -> Path:
    state = p.state().get(key) or {}
    gid = state.get("generation_id")
    if gid:
        try:
            current = lumos.generation(gid)
            if current.get("status") in ("Failed", "Cancelled"):
                gid = None
        except (RuntimeError, net.HttpError):
            gid = None
    if not gid:
        submitted = submit()
        gid = submitted.get("generation_id") or submitted.get("id")
        p.remember(key, {"generation_id": gid, "submitted": time.strftime("%H:%M:%S"), "fingerprint": fingerprint})
        _log(f"{key}: submitted {gid}")
    done = lumos.wait(gid, timeout=timeout, poll=8)
    url = lumos.result_urls(done)[0]
    tmp = dst.with_name(dst.stem + ".download" + suffix)
    net.download(url, tmp, timeout=600)
    tmp.replace(dst)
    p.remember(key, {"generation_id": gid, "done": True, "fingerprint": fingerprint or state.get("fingerprint")})
    _log(f"{key}: saved {dst.name}")
    return dst


def _gather(futures: dict) -> dict:
    """{future: name} -> {name: result or Exception}, logging every failure while the others keep going."""
    results = {}
    for f in cf.as_completed(futures):
        name = futures[f]
        try:
            results[name] = f.result()
        except Exception as error:   # report every failure, keep the others going
            results[name] = error
            _log(f"{name}: FAILED {error}")
            traceback.print_exception(error)
    return results


def _parallel(jobs: dict, workers: int) -> dict:
    """Run {name: thunk} concurrently; returns {name: result or Exception}."""
    with cf.ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        return _gather({pool.submit(fn): name for name, fn in jobs.items()})


_UPLOADS: dict = {}
_UPLOAD_LOCK = threading.Lock()


def _light(path: Path, limit: int = 3_000_000) -> Path:
    """Large reference images go up as high-quality JPEG (the service times out fetching big PNGs). The copy goes
    to the data folder's cache, never next to the user's own asset images."""
    path = Path(path)
    if path.suffix.lower() not in (".png", ".webp") or path.stat().st_size <= limit:
        return path
    from PIL import Image
    stat = path.stat()
    out = cache_dir() / "refs" / f"{path.stem}-{_fingerprint(path.resolve(), stat.st_size, stat.st_mtime_ns)}.jpg"
    if not out.exists():
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_name(out.stem + f".{threading.get_ident()}.tmp.jpg")
        with Image.open(path) as im:
            im.convert("RGB").save(tmp, "JPEG", quality=92)
        tmp.replace(out)
    return out


def _upload(path: Path, kind: str) -> dict:
    """Upload once per file version and kind (a redrawn keyframe at the same path goes up again)."""
    path = _light(path)
    stat = path.stat()
    key = (str(path), stat.st_size, stat.st_mtime_ns, kind)
    with _UPLOAD_LOCK:
        cached = _UPLOADS.get(key)
    if cached is None:
        cached = lumos.upload(path, kind)
        with _UPLOAD_LOCK:
            _UPLOADS[key] = cached
    return dict(cached)


# ---------------------------------------------------------------- images

def _draw(p: Project, key: str, prompt: str, refs: list[Path], dst: Path) -> Path:
    """One Codex image_gen call: the prompt with the reference images attached in order, saved to dst."""
    threads = []
    codex_image.generate(prompt, dst, [_light(r) for r in refs], aspect=_image_aspect(p), on_thread=threads.append)
    p.remember(key, {"codex_thread": threads[-1] if threads else None, "done": True,
                     "fingerprint": _fingerprint(prompt, *refs)})
    _log(f"{key}: saved {dst.name} (codex {threads[-1] if threads else '?'})")
    return dst


def _cast_map(p: Project, script: dict) -> dict:
    return {c["id"]: {**c, "path": p.asset_path(c["asset"])} for c in script.get("cast", [])}


def plate_prompt(s: dict, loc: dict) -> str:
    return f"{s.get('style', '')}\nEstablishing environment plate for a live-action film: {loc['plate_prompt']}\n{NO_TEXT}"


def plates(p: Project, only: list[str] | None = None, force: bool = False, workers: int = 6) -> dict:
    s = p.script()
    jobs = {}
    for loc in s.get("locations", []):
        if only and loc["id"] not in only:
            continue
        dst = p.path("plates", f"{loc['id']}.png")
        if dst.exists() and not force:
            continue
        jobs[loc["id"]] = lambda loc=loc, dst=dst: _draw(p, f"plate:{loc['id']}", plate_prompt(s, loc), [], dst)
    p.path("plates").mkdir(parents=True, exist_ok=True)
    return _parallel(jobs, workers)


_PLATE_LOCKS: dict = {}
_PLATE_GUARD = threading.Lock()


def _ensure_plate(p: Project, s: dict, location: str | None) -> None:
    """Draw a missing location plate once, however many keyframe jobs of that location ask for it at the same time."""
    loc = next((l for l in s.get("locations", []) if l.get("id") == location), None)
    dst = p.path("plates", f"{location}.png")
    if not loc or not loc.get("plate_prompt") or dst.exists():
        return
    with _PLATE_GUARD:
        lock = _PLATE_LOCKS.setdefault((str(p.dir), location), threading.Lock())
    with lock:
        if not dst.exists():
            _draw(p, f"plate:{location}", plate_prompt(s, loc), [], dst)


# A staging master is one wide frame per location, drawn after its plate: every character of the location standing in
# the blocking from the main camera. Every keyframe of that location takes it as a reference, so the people's sides,
# facing and heights and the room's layout carry over between clip groups that are generated apart (the plate alone
# has no people, and keyframes are drawn in parallel, blind to each other).

def location_cast(s: dict, location: str | None) -> list[str]:
    """Cast ids seen in the location's shots, in order of first appearance."""
    return list(dict.fromkeys(w for x in s.get("shots", []) if x.get("location") == location for w in x.get("cast", [])))


def wants_master(s: dict, location: str | None) -> bool:
    """A location gets a master when two or more of its shots have people in them (one shot has nothing to match)."""
    return sum(1 for x in s.get("shots", []) if x.get("location") == location and x.get("cast")) >= 2


def master_prompt(p: Project, s: dict, loc: dict) -> tuple[str, list[Path]]:
    cast = _cast_map(p, s)
    refs, legend = [], []
    for who in location_cast(s, loc["id"]):
        c = cast[who]
        refs.append(c["path"])
        legend.append(f"Image {len(refs)} = {c['name']} (character sheet; use this exact face, hair, body shape and "
                      f"costume; do NOT copy hand-held props from the sheet): {c.get('look_en', '')}")
    plate = p.path("plates", f"{loc['id']}.png")
    if plate.exists():
        refs.append(plate)
        legend.append(f"Image {len(refs)} = the location plate; this exact place, layout, lighting and colour palette.")
    names = "、".join(cast[w]["name"] for w in location_cast(s, loc["id"]))
    prompt = "\n".join([
        s.get("style", ""), "Reference images:", *legend,
        f"Staging master of this location: one wide shot from the main camera position showing the whole space and "
        f"every character ({names}) in their fixed places, each person fully visible and clearly separated, nobody "
        f"cut off by the frame edge. Every later shot of this location copies where each person stands, which way "
        f"they face, their relative heights, and where the doors, windows and key props are.",
        f"Place: {loc.get('plate_prompt', '')}",
        *([f"Staging (keep exactly; left/right as seen from this main camera): {loc['blocking']}"]
          if loc.get("blocking") else []),
        *([f"Background: {loc['background_motion']}"] if loc.get("background_motion") else []),
        "Photorealistic live-action film still, natural skin texture, cinematic lighting, real people (not 3D, "
        "not cartoon).", SNOW_STILL, NO_TEXT])
    return prompt, refs


def draw_master(p: Project, s: dict, loc: dict) -> Path:
    """The location's staging master; its plate is drawn first when it is missing."""
    _ensure_plate(p, s, loc["id"])
    prompt, refs = master_prompt(p, s, loc)
    p.path("masters").mkdir(parents=True, exist_ok=True)
    write(p.path("masters", f"{loc['id']}.prompt.txt"), prompt)
    return _draw(p, f"master:{loc['id']}", prompt, refs, p.path("masters", f"{loc['id']}.png"))


def _ensure_master(p: Project, s: dict, location: str | None) -> None:
    """Draw a missing staging master once, however many keyframe jobs of the location ask for it at the same time."""
    loc = next((l for l in s.get("locations", []) if l.get("id") == location), None)
    dst = p.path("masters", f"{location}.png")
    if not loc or not loc.get("plate_prompt") or not wants_master(s, location) or dst.exists():
        return
    with _PLATE_GUARD:
        lock = _PLATE_LOCKS.setdefault((str(p.dir), "master", location), threading.Lock())
    with lock:
        if not dst.exists():
            draw_master(p, s, loc)


def masters(p: Project, only: list[str] | None = None, force: bool = False, workers: int = 6) -> dict:
    """Staging masters of the locations that want one (wants_master); `only` names locations."""
    s = p.script()
    jobs = {}
    for loc in s.get("locations", []):
        if (only and loc["id"] not in only) or not loc.get("plate_prompt") or not wants_master(s, loc["id"]):
            continue
        if p.path("masters", f"{loc['id']}.png").exists() and not force:
            continue
        jobs[loc["id"]] = lambda loc=loc: draw_master(p, s, loc)
    return _parallel(jobs, workers)


def draw_keyframe(p: Project, s: dict, shot: dict) -> Path:
    """A shot's keyframe; its location plate and staging master (references) are drawn first when missing."""
    _ensure_plate(p, s, shot.get("location"))
    if shot.get("cast"):
        _ensure_master(p, s, shot.get("location"))
    prompt, refs = keyframe_prompt(p, s, shot)
    write(p.path("keyframes", f"{shot['id']}.prompt.txt"), prompt)
    return _draw(p, f"keyframe:{shot['id']}", prompt, refs, p.path("keyframes", f"{shot['id']}.png"))


def keyframe_prompt(p: Project, s: dict, shot: dict) -> tuple[str, list[Path]]:
    cast = _cast_map(p, s)
    refs, legend = [], []
    for who in shot.get("cast", []):
        c = cast[who]
        refs.append(c["path"])
        legend.append(f"Image {len(refs)} = {c['name']} (character sheet; use this exact face, hair, body shape and "
                      f"costume; do NOT copy hand-held props from the sheet such as canes, ropes or bags unless the shot "
                      f"asks for them): {c.get('look_en', '')}")
    plate = p.path("plates", f"{shot.get('location')}.png")
    if plate.exists():
        refs.append(plate)
        legend.append(f"Image {len(refs)} = the location plate; keep this environment, lighting and colour palette.")
    master = p.path("masters", f"{shot.get('location')}.png")
    if shot.get("cast") and master.exists():
        refs.append(master)
        legend.append(f"Image {len(refs)} = the staging master of this location (wide view from the main camera): keep "
                      f"exactly where each person stands, which way they face, their relative heights, and where the "
                      f"doors, windows and key props are; this shot only moves the camera (its own angle, size and "
                      f"framing below), the poses, expressions and things in hand come from the shot description, and "
                      f"only the people this shot describes appear in it.")
    staging = []
    loc = next((l for l in s.get("locations", []) if l.get("id") == shot.get("location")), {})
    if loc.get("blocking") and shot.get("cast"):
        staging.append(f"Fixed staging for this location, identical in every shot here (keep left/right sides, facing "
                       f"and relative heights; a reverse angle moves the camera, not the people): {loc['blocking']}")
    shots = s.get("shots", [])
    i = next((k for k, x in enumerate(shots) if x.get("id") == shot.get("id")), 0)
    if i and shots[i - 1].get("end_state") and shots[i - 1].get("location") == shot.get("location"):
        staging.append(f"Continuity: the previous shot ended like this, so props in hand, clothes and anything that "
                       f"already happened carry over: {shots[i - 1]['end_state']}")
    behind = shot.get("background") or loc.get("background_motion")
    if behind:
        staging.append(f"Background of this shot (draw these elements caught mid-motion: smoke mid-drift, a flag "
                       f"mid-flap, flames licking up, extras mid-step or mid-swing, so the video can carry the motion "
                       f"on; the background is a real place, never plain sky or an empty snowfield): {behind}")
    vertical = p.brief["aspect"] == "9:16" and "middle band" not in shot["keyframe_prompt"]
    prompt = "\n".join([s.get("style", ""), "Reference images:", *legend, *staging,
                        f"Shot ({shot.get('shot', '')}): {shot['keyframe_prompt']}",
                        "This is the first frame of a live-action film shot, photorealistic, natural skin texture, "
                        "cinematic lighting, real people (not 3D, not cartoon)."
                        + (" Every character is caught mid-expression and mid-gesture (brows, eyes, mouth and hands "
                           "already acting), never a neutral or posed face." if shot.get("cast") else ""),
                        *([VERTICAL_SAFE] if vertical else []), SNOW_STILL, NO_TEXT])
    return prompt, refs


# A keyframe with motion-blurred snow streaks painted over the sky gets animated as a frozen backdrop: Magi keeps
# the streaks where they are. Only a few sharp flakes go into the still; the video prompt makes the snow fall.
SNOW_STILL = ("Falling snow, if any, appears only as a few small sharp separate flakes in mid-air; do NOT paint "
              "motion-blurred snow streaks, a snowfall texture or a hazy snow overlay across the background or sky "
              "(the snowfall is animated later). Snow lying on the ground and on clothes is fine.")
SNOW_MOVING = ("背景要像真实外景一样是活的：远处的风雪雾气被风吹着缓缓翻滚流动，地面积雪被风吹起贴地飘移，天上的云在移动，"
               "空中有适量细雪随风斜着飘落（自然、不要铺满画面），人物的头发、毛领和衣角被风吹动；"
               "背景绝不能像一张静止的照片或贴图；")
# The first frame is a still image, so Magi tends to keep everything it was not told to move frozen in place.
# Naming each background element and how it moves (script: location background_motion, shot background) is what
# brings the background to life; these lines make the named motion start on frame one and keep going.
BG_MOVING = ("背景里写到的会动的东西（烟、火、旗、布帘、蒸汽、灯、群演、飘雪）从第一帧就开始动，整段一直在动，"
             "不要等人物说完才动，也不要动一下就停；")
EXTRAS_MOVING = ("画面里的群演、路人和窗内的人也全程在动（吃饭、说笑、举杯、转头、走动），不能像照片一样定格不动；")


def _keyframe_jobs(p: Project, s: dict, only: list[str] | None, force: bool) -> dict:
    needed = needed_keyframes(s)
    p.path("keyframes").mkdir(parents=True, exist_ok=True)
    jobs = {}
    for shot in s["shots"]:
        sid = shot["id"]
        if (only and sid not in only) or (not only and sid not in needed):
            continue
        if p.path("keyframes", f"{sid}.png").exists() and not force:
            continue
        jobs[sid] = lambda shot=shot: draw_keyframe(p, s, shot)
    return jobs


def keyframes(p: Project, only: list[str] | None = None, force: bool = False, workers: int = 8) -> dict:
    """First frames for the shots a clip starts from (needed_keyframes); shots named in `only` are always drawn.
    A missing location plate and staging master are drawn first, and only that location's keyframes wait for them."""
    return _parallel(_keyframe_jobs(p, p.script(), only, force), workers)


def images(p: Project, workers: int = 8) -> dict:
    """Every missing image in one go: the plates, the staging masters, the keyframes the clips need (each as soon as
    its plate and master exist) and the cover, then the review sheet (review/keyframes.jpg) with all of them."""
    s = p.script()
    jobs = _keyframe_jobs(p, s, None, False)
    if not p.path("cover.png").exists():
        jobs["cover"] = lambda: cover(p)
    results = _parallel(jobs, workers)
    try:
        results["sheet"] = contact_sheet(p)
    except ValueError:                  # nothing drawn yet
        pass
    return results


def contact_sheet(p: Project) -> Path:
    """Plates, staging masters, keyframes and cover side by side with labels (review/keyframes.jpg)."""
    s = p.script()
    items = [(p.path("plates", f"{l['id']}.png"), f"plate {l['id']}") for l in s.get("locations", [])]
    items += [(p.path("masters", f"{l['id']}.png"), f"master {l['id']}") for l in s.get("locations", [])]
    items += [(p.path("keyframes", f"{x['id']}.png"), x["id"]) for x in s["shots"]]
    items.append((p.path("cover.png"), "cover"))
    have = [(f, label) for f, label in items if f.exists()]
    return media.image_grid([f for f, _ in have], p.path("review", "keyframes.jpg"), columns=5, width=420,
                            labels=[label for _, label in have])


def cover(p: Project, force: bool = False) -> Path:
    s = p.script()
    dst = p.path("cover.png")
    if dst.exists() and not force:
        return dst
    if force:
        p.remember("cover", None)
    c = s.get("cover", {})
    cast = _cast_map(p, s)
    refs = [cast[x]["path"] for x in list(cast)[:3]]
    legend = "\n".join(f"Image {i + 1} = {cast[x]['name']}: {cast[x].get('look_en', '')}" for i, x in enumerate(list(cast)[:3]))
    prompt = (f"{s.get('style', '')}\nMobile game ad cover / thumbnail for a live-action short drama, eye-catching, "
              f"high contrast, dramatic.\nReference images:\n{legend}\n{c.get('prompt', '')}\n"
              f"Large bold Chinese title text exactly 「{c.get('title', '')}」"
              + (f" and a smaller subtitle 「{c.get('subtitle')}」" if c.get("subtitle") else "")
              + ", heavy sans-serif, white or gold with thick dark outline, perfectly legible, no other text, no watermark.")
    write(p.path("cover.prompt.txt"), prompt)
    return _draw(p, "cover", prompt, refs, dst)


# ---------------------------------------------------------------- clips

def gen_seconds(shot: dict) -> int:
    """Magi spreads the lines over the whole generation, so it gets the least time the lines need at a brisk pace
    (4 s is its minimum): <=16 chars 4 s, <=24 chars 5 s, more 6 s."""
    chars = sum(creative.chars(d.get("line", "")) for d in shot.get("dialogue", []))
    need = 4 if chars <= 16 else 5 if chars <= 24 else 6
    if shot.get("gen_seconds"):
        # the script may add time, never take it away (a 20-character shot in 4 s loses its last word):
        # +2 s at most, +1 for action and +1 more when Magi still cuts the last word at the clip end
        return max(need, min(need + 2 if chars else 12, int(shot["gen_seconds"])))
    return need


def _style_tail(shots: list[dict], multi: bool = False, move: str = "") -> str:
    """What every clip prompt ends with: realism, acting, living background and extras, speech pace, sound."""
    talk = any(x.get("dialogue") for x in shots)
    end = "它所属的镜头" if multi else "镜头"
    pace = ("台词用中文普通话说出，口型同步；像网剧短剧吵架一样语速快、节奏紧：镜头一开始就立刻开口，"
            f"一句接一句不停顿，说完马上接动作反应；最后一个字在{end}结束前约半秒就说完，"
            "剩下的时间用表情或动作收住，不要一直说到最后一帧；" if talk else "")
    if any(len({d.get("who") for d in x.get("dialogue", [])}) > 1 for x in shots):
        pace += "画面里的人按台词顺序轮流说话，说话的人嘴动，其他人不说话只做反应；"
    if multi and talk:
        pace += "每句台词只在它所属的镜头里说，不拖进下一个镜头；"
    perform = ("表演像短剧演员：表情随台词实时变化、有起有落，眉毛、眼神、嘴角、头部和肩膀一直有细节动作，"
               "说话时带手势；不要面无表情地念台词，不要僵住不动，不要一个表情从头摆到尾；不说话的人也要有明显的表情反应；"
               if any(x.get("cast") for x in shots) else "")
    snowy = any("雪" in x.get("video_prompt", "") + x.get("keyframe_prompt", "")
                or "snow" in x.get("keyframe_prompt", "").lower() for x in shots)
    return ("写实真人电影质感，真人演员表演，表情生动夸张但真实；保持人物外观、服装与场景一致；" + perform + move
            + BG_MOVING + (SNOW_MOVING if snowy else "") + EXTRAS_MOVING + pace + "保留环境音（风雪声等）；画面中不要出现字幕或任何新增文字。")


def must_show(shot: dict) -> str:
    """The plot event a shot exists for (a cause, a change, a reveal), stated first so Magi does not lose it among the
    background, acting and staging notes: in the long prompts it is the action that went missing or half-done."""
    return f"本镜必须拍清楚：{shot['must_show']}（动作完整做完、幅度大、一眼看得清）。"


def video_prompt(p: Project, s: dict, shot: dict) -> str:
    """The prompt of a shot generated alone."""
    move = (f"镜头：{shot.get('shot', '')}，运镜：{shot['camera']}，从首帧构图开始，按写的顺序做完整，运动平稳连贯、不抖、"
            f"不突然跳景别，不新增人物；" if shot.get("camera") else "")
    acting = (f"表演节拍：{shot['acting']}\n" if shot.get("acting") else "")
    if shot.get("end_state"):
        acting += f"末态：这一镜结束时{shot['end_state']}；动作做完整，不提前停住。\n"
    loc = next((l for l in s.get("locations", []) if l.get("id") == shot.get("location")), {})
    if shot.get("background") or loc.get("background_motion"):
        acting += f"背景（全程在动）：{shot.get('background') or loc['background_motion']}\n"
    tail = _style_tail([shot], move=move)
    first = must_show(shot) + "\n" if shot.get("must_show") else ""
    if shot.get("mode") == "reference":
        cast = _cast_map(p, s)
        legend = "；".join(f"参考图{i + 1}是{cast[w]['look_zh']}（{cast[w]['name']}）" for i, w in enumerate(shot.get("cast", [])))
        return f"{legend}。\n{first}{shot['video_prompt']}\n{acting}{tail}"
    return f"{first}{shot['video_prompt']}\n{acting}{tail}"


# A clip group is several consecutive shots of one location generated as ONE Magi clip with timed hard cuts, then split
# at the cuts into clips/<shot>.mp4. Shots generated one by one each re-invent the room, so staging, props and faces
# drift from cut to cut; inside one generation they stay put. Magi takes up to 30 s and any number of shots (the
# agent sizes groups by their length and shots). In 8 groups of 21-28 s the cuts still landed within 0.2 s of plan and
# every line stayed in its shot; what slips past ~15 s is faces, outfits and props drifting from the first frame, so
# long groups restate each character's look (LONG_GROUP).
GROUP_MAX_SECONDS = 30
LONG_GROUP = 15


def shot_window(shot: dict) -> float:
    """Seconds a shot gets inside a clip group: its planned length, or enough for its lines at ~4 c/s plus a beat
    (Magi stretches lines over whatever it is given), 1.5-6 s; `window` in the script overrides."""
    if shot.get("window"):
        return float(shot["window"])
    n = sum(creative.chars(d.get("line", "")) for d in shot.get("dialogue", []))
    planned = float(shot.get("seconds", 2.5))
    return round(min(6.0, max(1.5, planned, n / 4.0 + 0.7 if n else 0)), 2)


def clip_groups(s: dict) -> list[dict]:
    """[{"id", "shots": [shot dicts], "mode"}] in script order. The script may list them itself
    ("clip_groups": [["S01", "S02"], {"shots": ["S03", "S04"], "mode": "reference"}, ...]; unlisted shots go alone);
    otherwise consecutive shots in the same location join up to GROUP_MAX_SECONDS. A shot with
    "solo": true, or the old per-shot "mode": "reference", is generated alone."""
    shots = s.get("shots", [])
    by_id = {x["id"]: x for x in shots}
    groups = []
    if s.get("clip_groups"):
        listed = {}
        for g in s["clip_groups"]:
            ids = list(g) if isinstance(g, list) else list(g.get("shots", []))
            mode = "frames" if isinstance(g, list) else g.get("mode", "frames")
            for sid in ids:
                listed[sid] = (tuple(ids), mode)
        seen = set()
        for x in shots:
            ids, mode = listed.get(x["id"], ((x["id"],), x.get("mode", "frames")))
            if ids in seen:
                continue
            seen.add(ids)
            groups.append({"shots": [by_id[i] for i in ids], "mode": mode})
    else:
        for x in shots:
            alone = bool(x.get("solo")) or x.get("mode") == "reference"
            g = groups[-1] if groups else None
            if (g and not alone and not g["alone"] and x.get("location") == g["shots"][0].get("location")
                    and sum(map(shot_window, g["shots"])) + shot_window(x) <= GROUP_MAX_SECONDS):
                g["shots"].append(x)
            else:
                groups.append({"shots": [x], "mode": x.get("mode", "frames"), "alone": alone})
    for g in groups:
        g.pop("alone", None)
        ids = [x["id"] for x in g["shots"]]
        g["id"] = ids[0] if len(ids) == 1 else f"{ids[0]}-{ids[-1]}"
    return groups


def group_timing(shots: list[dict]) -> tuple[int, list[tuple[float, float]]]:
    """The generation length (whole seconds, 4-30) and each shot's (start, end) inside it."""
    windows = [shot_window(x) for x in shots]
    total = max(4, min(30, math.ceil(sum(windows) - 1e-6)))
    scale = total / sum(windows)
    spans, t = [], 0.0
    for w in windows:
        spans.append((round(t, 2), round(t + w * scale, 2)))
        t += w * scale
    return total, spans


def group_prompt(p: Project, s: dict, g: dict) -> str:
    """One prompt for several shots: the shared space first, then each shot with its time, size, move, action and lines."""
    shots = g["shots"]
    total, spans = group_timing(shots)
    loc = next((l for l in s.get("locations", []) if l.get("id") == shots[0].get("location")), {})
    head = [f"这是一段 {total} 秒的连续短剧片段，共 {len(shots)} 个镜头，严格按下面的时间硬切换镜头（直接硬切，"
            "不要转场、不要淡入淡出、不要多切或少切）。所有镜头是同一场景、同一时刻、同一批人：人物的左右站位、朝向、"
            "相对高矮、服装、发型、手里的道具和光线在镜头之间完全一致；换镜头只换机位和景别，人不瞬移，不新增人物；"
            "每个镜头的背景都是同一个地点（近景、仰拍时背后也是这里的建筑和街景），不要变成天空、云层或空旷雪原。"]
    if g["mode"] == "reference":
        cast = _cast_map(p, s)
        who = list(dict.fromkeys(w for x in shots for w in x.get("cast", [])))
        legend = [f"参考图{i + 1}是{cast[w]['look_zh']}（{cast[w]['name']}）的定妆照" for i, w in enumerate(who)]
        frames = [k for k, x in enumerate(shots, 1) if p.path("keyframes", f"{x['id']}.png").exists()]
        legend += [f"参考图{len(who) + j + 1}是镜头{k}的构图" for j, k in enumerate(frames)]
        head.append("；".join(legend) + "。")
    else:
        head.append("视频的第一帧就是镜头1的第一帧。")
    if total > LONG_GROUP:
        cast = _cast_map(p, s)
        who = [cast[w] for w in dict.fromkeys(w for x in shots for w in x.get("cast", [])) if w in cast]
        looks = "；".join(f"{c['name']}：{c['look_zh']}" for c in who if c.get("look_zh"))
        head.append("这段较长，从头到尾每个人的脸型、五官、发型、服装颜色款式和手里的道具都和第一帧一模一样，"
                    "后半段也不能变脸、变衣服、变道具" + (f"（{looks}）" if looks else "") + "。")
    if loc.get("blocking"):
        head.append(f"固定站位：{loc['blocking']}")
    if loc.get("background_motion"):
        head.append("这个地点背景里一直在动的东西（每个镜头里看得见的那部分从第一帧起就在动，镜头之间不停）："
                    + loc["background_motion"])
    body = []
    for k, (x, (a, b)) in enumerate(zip(shots, spans), 1):
        part = f"镜头{k}（{a:g}–{b:g}秒）：{x.get('shot', '')}"
        if x.get("camera"):
            part += f"，运镜：{x['camera']}"
        part += "。" + (must_show(x) if x.get("must_show") else "") + x.get("video_prompt", "")
        if x.get("background"):
            part += f" 背景（在动）：{x['background']}"
        if x.get("acting"):
            part += f" 表演：{x['acting']}"
        if x.get("end_state"):
            part += f" 这一镜结束时：{x['end_state']}"
        body.append(part)
    return "\n".join(head + body + [_style_tail(shots, multi=True)])


def group_problems(s: dict) -> list[str]:
    """Clip groups that cannot work: unknown or out-of-order shots, two locations, too long for one generation."""
    problems, order = [], [x["id"] for x in s.get("shots", [])]
    for g in s.get("clip_groups") or []:
        ids = list(g) if isinstance(g, list) else list(g.get("shots", []))
        if any(i not in order for i in ids):
            problems.append(f"clip group {ids}: unknown shot")
            continue
        k = [order.index(i) for i in ids]
        if k != list(range(k[0], k[0] + len(k))):
            problems.append(f"clip group {ids}: shots must be consecutive and in script order")
    for g in clip_groups(s) if not problems else []:
        total = sum(map(shot_window, g["shots"]))
        if len({x.get("location") for x in g["shots"]}) > 1:
            problems.append(f"clip group {g['id']}: more than one location")
        if total > GROUP_MAX_SECONDS:
            problems.append(f"clip group {g['id']}: {total:.1f}s of shots; keep a generation to {GROUP_MAX_SECONDS}s")
    return problems


def needed_keyframes(s: dict) -> set:
    """Shots whose keyframe a clip uses: the first shot of a frames group, every shot of a reference group."""
    out = set()
    for g in clip_groups(s):
        out |= {x["id"] for x in (g["shots"] if g["mode"] == "reference" else g["shots"][:1])}
    return out


def split_group(p: Project, g: dict, src: Path) -> dict:
    """Cut a group clip into clips/<shot>.mp4 at its hard cuts (frame-difference spikes) near the planned times.
    Each shot gets clips/<shot>.src.json; a planned cut with no spike nearby is used as planned and reported."""
    shots = g["shots"]
    total, spans = group_timing(shots)
    rate = next(x for x in media.probe(src)["streams"] if x["codec_type"] == "video")["r_frame_rate"]
    num, den = (float(v) for v in rate.split("/"))
    fps = num / den
    diffs = media.motion(src)
    n_frames = len(diffs)
    peaks = cut_peaks(diffs)
    cuts, report, blends = [0], [], set()   # blends: cuts whose frame before is a dissolve frame, dropped
    for k, (a, _) in enumerate(spans[1:], 1):
        want = round(a * fps)
        near = [i for i in peaks if abs(i - want) <= 1.5 * fps and i > cuts[-1] + 0.5 * fps]
        weak = [] if near else weak_cuts(diffs, want, fps, cuts[-1])
        if near or weak:
            i = min(near, key=lambda i: abs(i - want)) if near else max(weak, key=lambda i: diffs[i])
            report.append({"cut": k, "planned": a, "found": round(i / fps, 3), "diff": round(diffs[i], 1),
                           **({} if near else {"weak": True})})
            if not near:
                blends.add(i)
                _log(f"{g['id']}: weak hard cut at {i / fps:.2f}s (planned {a:.2f}s, before {shots[k]['id']}) -- check it")
        else:
            i = max(cuts[-1] + 1, min(n_frames - 1, want))
            report.append({"cut": k, "planned": a, "found": None})
            _log(f"{g['id']}: no hard cut near {a:.2f}s (before {shots[k]['id']}); split at the planned time -- check it")
        cuts.append(i)
    cuts.append(n_frames)
    extra = [round(i / fps, 2) for i in peaks if all(abs(i - c) > 2 for c in cuts[1:-1])]
    if extra:
        _log(f"{g['id']}: extra cuts inside the clip at {extra}s -- check the shot sheets")

    def cut(k: int, x: dict) -> None:
        dst = p.path("clips", f"{x['id']}.mp4")
        a, b = cuts[k], cuts[k + 1] - (cuts[k + 1] in blends)
        p.path("clips", f"{x['id']}.qa.json").unlink(missing_ok=True)          # the old QA is for the old clip
        # an intermediate (the final cut re-encodes it): visually lossless CRF 12, fast preset
        media.run([media.FFMPEG, "-v", "error", "-y", "-i", src,
                   "-vf", f"trim=start_frame={a}:end_frame={b},setpts=PTS-STARTPTS",
                   "-af", f"atrim=start={a / fps:.4f}:end={b / fps:.4f},asetpts=PTS-STARTPTS",
                   "-r", f"{fps:g}", "-c:v", "libx264", "-crf", "12", "-preset", "veryfast", "-pix_fmt", "yuv420p",
                   "-c:a", "aac", "-b:a", "192k", dst])
        write(p.path("clips", f"{x['id']}.src.json"), {"group": g["id"], "index": k, "of": len(shots),
                                                        "start": round(a / fps, 3), "end": round(b / fps, 3)})
    with cf.ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(cut, range(len(shots)), shots))
    info = {"id": g["id"], "shots": [x["id"] for x in shots], "mode": g["mode"], "seconds": total, "planned": spans,
            "cuts": report, "extra_cuts": extra}
    write(p.path("clips", "groups", f"{g['id']}.json"), info)
    return info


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


def weak_cuts(diffs: list[float], want: int, fps: float, after: int) -> list[int]:
    """When no clear cut is near a planned one: frames within 0.75 s of it that still spike (CUT_DIFF, the highest
    within 3 frames, twice the calmer side and CUT_OVER x the busier one). Magi sometimes cuts between two dark,
    similar shots (diff 21 over ~9 around it at 17.6 s of a 28 s group); splitting at the planned time instead left
    frames of one shot in the next."""
    out = []
    for i in range(max(after + int(0.5 * fps), want - int(0.75 * fps)), min(len(diffs), want + int(0.75 * fps) + 1)):
        d = diffs[i]
        if d < CUT_DIFF or d < max(diffs[max(1, i - 3):i + 4]):
            continue
        sides = [sorted(w)[len(w) // 2] if w else 0.0 for w in (diffs[max(1, i - 6):i], diffs[i + 2:i + 8])]
        if d >= 2 * min(sides) and d >= CUT_OVER * max(sides):
            out.append(i)
    return out


def clips(p: Project, only: list[str] | None = None, force: bool = False, workers: int = 8, solo: bool = False,
          check: bool = True) -> dict:
    """Generate the clips by clip group (see clip_groups). `only` picks the groups that hold those shots, and a group is
    always generated whole; `solo` generates the picked shots one by one instead (see _solo_job for its first frame).
    A missing first keyframe (and its plate) is drawn inside the clip's own job, so one gap never stops the others.
    With `check` every new clip gets its QA (sheet + transcript) as soon as it is cut, while the other groups are still being
    generated; existing clips without a qa.json get theirs too. Results: {group id: ..., "qa:Sxx": ...}."""
    s = p.script()
    aspect = p.brief["aspect"]
    by_id = {x["id"]: x for x in s["shots"]}
    p.path("clips", "groups").mkdir(parents=True, exist_ok=True)
    groups = ([{"id": x["id"], "shots": [x], "mode": x.get("mode", "frames")} for x in s["shots"] if x["id"] in only]
              if solo and only else clip_groups(s))
    qa_pool = cf.ThreadPoolExecutor(max_workers=max(2, workers)) if check else None
    qa_futures, qa_lock = {}, threading.Lock()

    def then_check(ids: list[str]) -> None:
        if qa_pool:
            with qa_lock:
                qa_futures.update({qa_pool.submit(qa_one, p, by_id[i]): f"qa:{i}" for i in ids})

    jobs = {}
    for g in groups:
        ids = [x["id"] for x in g["shots"]]
        if only and not set(ids) & set(only):
            continue
        if not force and all(p.path("clips", f"{i}.mp4").exists() for i in ids):
            then_check([i for i in ids if not p.path("clips", f"{i}.qa.json").exists()])
            continue
        make = _solo_job if len(ids) == 1 else _group_job
        jobs[g["id"]] = make(p, s, g if len(ids) > 1 else g["shots"][0], aspect, force, then_check)
    try:
        results = _parallel(jobs, workers)
    finally:
        if qa_pool:
            qa_pool.shutdown(wait=True)
    results.update(_gather(dict(qa_futures)))
    return results


def opening_frame(p: Project, sid: str) -> Path | None:
    """The opening of the shot's current clip as a still (clips/<shot>.first.png), or None without a clip: a solo
    re-shoot that starts from it keeps the people, costumes, props and staging its clip group gave the shot."""
    clip = p.path("clips", f"{sid}.mp4")
    if not clip.exists():
        return None
    start, _ = media.moving_range(clip)
    dst = p.path("clips", f"{sid}.first.png")
    media.run([media.FFMPEG, "-v", "error", "-y", "-ss", f"{start + 0.08:.3f}", "-i", clip, "-frames:v", "1",
               "-update", "1", dst])
    return dst


def _solo_job(p: Project, s: dict, shot: dict, aspect: str, force: bool, then=None):
    """One shot generated alone. Its first frame is its keyframe; a shot without one (any but the first of a clip
    group) starts from the opening of its current clip, and only a shot with neither gets a new keyframe drawn."""
    sid = shot["id"]
    dst = p.path("clips", f"{sid}.mp4")
    kf = p.path("keyframes", f"{sid}.png")
    reference = shot.get("mode") == "reference"
    # taken now, before this job (or a rerun of it) replaces the clip
    first = kf if kf.exists() or reference else opening_frame(p, sid)

    def job():
        nonlocal first
        if not reference and first is None:
            _log(f"{sid}: no keyframe and no clip -- drawing a keyframe first (look at it on the sheet)")
            first = draw_keyframe(p, s, shot)
        prompt = video_prompt(p, s, shot)
        write(p.path("clips", f"{sid}.prompt.txt"), prompt)
        seconds = gen_seconds(shot)
        if reference:
            cast = _cast_map(p, s)
            refs = [cast[w]["path"] for w in shot.get("cast", [])] + ([kf] if kf.exists() else [])

            def submit():
                return lumos.submit_image_to_video(prompt, [_upload(r, "image-to-video") for r in refs],
                                                   duration=seconds, aspect_ratio=aspect)
        else:
            refs = [first]

            def submit():
                return lumos.submit_frames_to_video(_upload(first, "image-to-video"), None, prompt, duration=seconds,
                                                    aspect_ratio=aspect)
        fp = _fingerprint(prompt, seconds, shot.get("mode"), *[_content(r) for r in refs])
        out = _wait_download(p, f"clip:{sid}", submit, dst, ".mp4", 3600, fingerprint=fp, reroll=force)
        p.path("clips", f"{sid}.src.json").unlink(missing_ok=True)
        p.path("clips", f"{sid}.qa.json").unlink(missing_ok=True)          # the old QA is for the old clip
        if then:
            then([sid])
        return out
    return job


def _group_job(p: Project, s: dict, g: dict, aspect: str, force: bool, then=None):
    key = f"clip:{g['id']}"

    def job():
        prompt = group_prompt(p, s, g)
        write(p.path("clips", "groups", f"{g['id']}.prompt.txt"), prompt)
        seconds, _ = group_timing(g["shots"])
        first = p.path("keyframes", f"{g['shots'][0]['id']}.png")
        if g["mode"] == "reference":
            cast = _cast_map(p, s)
            who = list(dict.fromkeys(w for x in g["shots"] for w in x.get("cast", [])))
            frames = [kf for kf in (p.path("keyframes", f"{x['id']}.png") for x in g["shots"]) if kf.exists()]
            refs = ([cast[w]["path"] for w in who] + frames)[:lumos.MAGI_LIMITS["images"]]

            def submit():
                return lumos.submit_image_to_video(prompt, [_upload(r, "image-to-video") for r in refs],
                                                   duration=seconds, aspect_ratio=aspect)
        else:
            if not first.exists():
                _log(f"{g['id']}: first keyframe missing -- drawing it (look at it on the sheet)")
                draw_keyframe(p, s, g["shots"][0])
            refs = [first]

            def submit():
                return lumos.submit_frames_to_video(_upload(first, "image-to-video"), None, prompt, duration=seconds,
                                                    aspect_ratio=aspect)
        fp = _fingerprint(prompt, seconds, g["mode"], *[_content(r) for r in refs])
        dst = p.path("clips", "groups", f"{g['id']}.mp4")
        _wait_download(p, key, submit, dst, ".mp4", 3600, fingerprint=fp, reroll=force)
        info = split_group(p, g, dst)
        if then:
            then(info["shots"])
        return info
    return job


# ---------------------------------------------------------------- QA

# Gemini only listens: the clip's audio goes alone, and the picture (people, faces, hands, lip sync, who speaks, camera
# move, background motion) is judged by the main agent on the contact sheet.
QA_PROMPT = """你是 AI 视频的台词质检，只听声音。这是一个买量短剧镜头生成结果的音频。
预期台词：{lines}
请：1) 逐字转写实际说出的中文台词，给出每句开始/结束秒数（精确到 0.05 秒）和说话人的声音（如：中年男声、年轻女声）；
   若与预期台词读音一致，用预期台词的写法（避免同音错字）；读音不一致就按听到的写（如把「领主」读成「领祖」），不要照抄预期台词。
2) 检查声音问题：有没有漏说或多说的句子、读错的字、最后一个字有没有被截断、是不是两句该由不同的人说却是同一个声音。
   背景人声、喘气、欢呼不算台词。没有问题就给空列表。
只输出 JSON：{{"lines":[{{"text":"","start":0,"end":0,"voice":""}}],"matches_script":true,"audio_issues":["问题"]}}"""


def qa_one(p: Project, shot: dict) -> dict:
    """QA of one clip -> <shot>.qa.json and <shot>.sheet.jpg: the contact sheet the main agent judges the picture on,
    and Gemini's transcript of the audio with times (snapped to the audio) and the problems it hears."""
    sid = shot["id"]
    clip = p.path("clips", f"{sid}.mp4")
    media.sheet(clip, p.path("clips", f"{sid}.sheet.jpg"), fps=2, columns=6, width=320)
    result = {"lines": [], "matches_script": True, "audio_issues": []}
    if shot.get("dialogue"):
        audio = media.audio_proxy(clip, p.path("clips", f"{sid}.audio.mp3"))
        lines = "；".join(f"“{d['line']}”" for d in shot["dialogue"])
        result = gemini.generate([QA_PROMPT.format(lines=lines), audio], json_out=True, thinking="high")
    rows = [l for l in result.get("lines", []) if isinstance(l, dict) and _number(l.get("start")) is not None
            and _number(l.get("end")) is not None]
    if len(rows) < len(result.get("lines", [])):
        _log(f"{sid}: QA dropped {len(result['lines']) - len(rows)} line(s) without times -- rerun qa --force if a line is missing")
    result["lines"] = media.snap_lines(media.energy(clip), [
        {**l, "rough": [_number(l["start"]), _number(l["end"])]} for l in rows])
    result["clip_seconds"] = media.duration(clip)
    write(p.path("clips", f"{sid}.qa.json"), result)
    _log(f"{sid}: QA {'matches' if result.get('matches_script', True) else 'DIFFERS from'} the script "
         f"{[l.get('text') for l in result['lines']]} {result.get('audio_issues') or ''}")
    return result


def _number(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def qa(p: Project, only: list[str] | None = None, force: bool = False, workers: int = 6) -> dict:
    jobs = {}
    for shot in p.script()["shots"]:
        sid = shot["id"]
        if (only and sid not in only) or not p.path("clips", f"{sid}.mp4").exists() \
                or (p.path("clips", f"{sid}.qa.json").exists() and not force):
            continue
        jobs[sid] = lambda shot=shot: qa_one(p, shot)
    return _parallel(jobs, workers)
