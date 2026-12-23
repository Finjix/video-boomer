"""Shoot the takes with Magi-2, split clip groups and prepare each shot for listening and looking.

Every take runs in 参考图片 mode with the people's character sheets, the location's staging diagrams
(boomer.drama.stage, drawn by code from the script) and the reference images Nano Banana 3 draws for it
(boomer.drama.stills): the location's plate, the staging master or the stage master of the moment it is in, and the
keyframes of its shots. A take is shot only once each of those images was looked at and accepted by the agent, so
every take of a location shares one place, light, layout and props, and the takes run at the same time.
A shot that names `continue_from` is also given the end of those shots (a relay frame), for what the people wear
and carry, and waits for them (without holding a worker slot); a take that others wait for is polled more often. A
relay frame is taken from a moment the picture review did not flag (no burned-in text, black, flash or still
picture, and where possible no extra person) and is picked again when that review changes; a take left with no
image at all falls back to the end of the film's first shot, for the look.

Every Magi-2 submission's generation id is written to state.json before waiting, so a rerun resumes the wait
instead of paying for a new generation (also a rerun of a `--force` command: force only replaces a generation that
already finished). A failed request is retried 4 times, 3 minutes apart (LUMOS_RETRIES), resubmitting only after the
generation itself failed; then the take is skipped and reported. A shot is reshot alone for quality at most
SHOT_RESHOOTS times and a group as a whole at most GROUP_RESHOOTS times (forced takes that replace clips), counted
apart. The clips replaced are kept to pick the best from (boomer.drama.takes). A take's listening and picture material is
prepared as soon as it is split.
"""
from __future__ import annotations

import concurrent.futures as cf
import contextlib
import hashlib
import json
import math
import os
import threading
import time
import traceback
from pathlib import Path

from boomer.drama import creative, dialogue, faces, look, media, stage, stills, takes
from boomer.drama.project import Project, cache_dir, file_lock, read, write

NO_TEXT = "画面里不出现字幕、水印、台标和多余的文字（脚本写明的牌子和屏幕除外）。"
SCALE = "人和物比例真实协调，像实拍一样，不为效果放大缩小；人坐进去的东西要装得下整个人，看得到腿或撑着边的手。"
REAL_TIME = "所有动作都是真实的正常速度，没有慢动作。"
# 9:16: subtitles sit at y~1530-1610 and the warning banner at y~1818-1894 of 1920
VERTICAL_SAFE = "竖版构图：人脸和关键道具放在画面中段，最上面约15%和最下面四分之一不放人脸和关键道具，那里要压字幕和警示条。"
LUMOS_RETRIES = 4          # retries after a failed Lumos request, then the clip is skipped and reported
LUMOS_RETRY_DELAY = 180    # seconds between them
LUMOS_POLL = 60            # seconds between status checks of a submitted generation
LUMOS_POLL_SOURCE = 20     # ... of a take whose frames later takes wait for
LUMOS_TIMEOUT_RETRIES = 4  # independent of other failures
SHOT_RESHOOTS = 4          # forced reshoots of one shot alone that already has a clip, counted in state.json as reshoot:<shot>
GROUP_RESHOOTS = 4         # ... of a whole group, counted as reshoot:<group>, not on its shots: it pays for every shot again
# Magi-2 takes 4-30 s: a shot alone may use all of it, a group (auto or manual) stays within GROUP_MAX_SECONDS.
GEN_MIN_SECONDS, GEN_MAX_SECONDS = 4, 30
GROUP_MAX_SECONDS = 15     # a reshoot of the group pays for all of it
RESOLUTION = "1080p"       # the only one Magi-2 renders (lumos_api sends it), and the size of the cut
MODEL = "magi-2"           # in the take fingerprint: a changed model or resolution never resumes an old job
MAX_IMAGES, MAX_PROMPT = 10, 15000
IMAGE_EDGE, IMAGE_PIXELS = (16, 10000), 16_000_000     # of a reference image
QA_WORKERS = 6             # local work per landed take; only the remote generations run wide
RELAY_PICK = "clean-2"     # how relay frames are chosen; a frame chosen another way is chosen again
RELAY_TRIES = 10           # candidate moments checked for drawn text, next to the moment asked for
AVOID_ZH = {"subtitle": "字幕", "text": "字", "black": "黑场", "flash": "闪烁", "still": "静帧"}


def _log(msg: str) -> None:
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def _fingerprint(*parts) -> str:
    return hashlib.sha1("\n".join(str(x) for x in parts).encode("utf-8")).hexdigest()[:16]


def _content(path: Path) -> str:
    """A file's content hash: a changed reference image changes the fingerprint, a touched or re-extracted
    identical one not."""
    return hashlib.sha1(Path(path).read_bytes()).hexdigest()[:16]


def _wait_download(p: Project, key: str, submit, dst: Path, *, fingerprint: str, reroll: bool = False,
                   poll: float = LUMOS_POLL, landed=None, replacing=None) -> Path:
    """Keep confirmed timeouts separate from other errors. Only terminal failures clear a saved ID. `landed` is given
    the downloaded file to work on, `replacing` is called just before it takes the place of `dst`."""
    from lumos_api import lumos
    errors = []
    failures = 0
    replaced = (p.state().get(key) or {}).get("generation_id")     # with reroll: the job a new one replaces
    while True:
        try:
            # A retry resumes the new job once one was submitted, never the one being replaced.
            again = reroll and (p.state().get(key) or {}).get("generation_id") == replaced
            return _wait_download_once(p, key, submit, dst, fingerprint=fingerprint, reroll=again, poll=poll,
                                       landed=landed, replacing=replacing)
        except Exception as error:
            if isinstance(error, ValueError) and not isinstance(error, (json.JSONDecodeError, UnicodeError)):
                raise
            last = error
            errors.append(f"{type(error).__name__}: {error}")
            if isinstance(error, lumos.GenerationFailed) and error.timed_out:
                attempt = p.state()[key]["timeouts"]
                limit = LUMOS_TIMEOUT_RETRIES
            else:
                failures += 1
                attempt, limit = failures, LUMOS_RETRIES
            if attempt > limit:
                break
            _log(f"{p.name} {key}: retry {attempt}/{limit} in {LUMOS_RETRY_DELAY // 60} min after: {errors[-1]}")
            time.sleep(LUMOS_RETRY_DELAY)
    raise RuntimeError(f"{key}: Lumos failed {len(errors)} times, skipped. "
                       + "; ".join(f"#{n} {e}" for n, e in enumerate(errors, 1))) from last


def _wait_download_once(p: Project, key: str, submit, dst: Path, *, fingerprint: str, reroll: bool = False,
                        poll: float = LUMOS_POLL, landed=None, replacing=None) -> Path:
    """Resume the saved job directly. Polling or download errors must not trigger a new paid submission."""
    from lumos_api import lumos, net
    state = p.state().get(key) or {}
    if state.get("fingerprint") != fingerprint or (reroll and state.get("done")):
        state = {}
    if state.get("timeouts", 0) > LUMOS_TIMEOUT_RETRIES:
        raise ValueError(f"{key}: server timeout retries exhausted")
    gid = state.get("generation_id")
    if not gid:
        submitted = submit()
        gid = submitted.get("generation_id") or submitted.get("id")
        if not gid:
            raise RuntimeError(f"{key}: submission returned no generation id")
        state = {**state, "generation_id": gid, "fingerprint": fingerprint}
        p.remember(key, state)
        _log(f"{p.name} {key}: submitted {gid}")
    else:
        _log(f"{p.name} {key}: resuming {gid}")
    try:
        done = lumos.wait(gid, timeout=None, poll=poll)
    except lumos.GenerationFailed as error:
        if error.generation.get("generation_id") != gid:
            raise ValueError(f"{key}: mismatched generation ID for {gid}") from error
        timeouts = state.get("timeouts", 0) + int(error.timed_out)
        p.remember(key, {"fingerprint": fingerprint, "timeouts": timeouts} if timeouts else None)
        raise
    tmp = dst.with_suffix(".download" + dst.suffix)
    net.download(lumos.result_urls(done)[0], tmp, timeout=600)
    if landed:
        landed(tmp)
    if replacing:
        replacing()
    tmp.replace(dst)
    p.remember(key, {**state, "done": True})
    _log(f"{p.name} {key}: saved {dst.name}")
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
_LOCKS: dict = {}
_LOCK_GUARD = threading.Lock()


def _asset_lock(key):
    """Parallel shots needing the same reference share just that reference's work."""
    with _LOCK_GUARD:
        return _LOCKS.setdefault(key, threading.Lock())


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


def check_image(path: Path) -> None:
    """Magi-2 takes reference images with edges of 16-10000 px and at most 16 million pixels."""
    from PIL import Image
    with Image.open(path) as im:
        w, h = im.size
    low, high = IMAGE_EDGE
    if not (low <= min(w, h) and max(w, h) <= high and w * h <= IMAGE_PIXELS):
        raise ValueError(f"{path}: {w}x{h} -- Magi-2 reference images need edges of {low}-{high} px and at most "
                         f"{IMAGE_PIXELS // 1_000_000} million pixels; scale it down")


def _upload(path: Path, kind: str) -> dict:
    """Upload once per file version and kind (a redrawn image at the same path goes up again)."""
    from lumos_api import lumos
    check_image(path)
    path = _light(path)
    stat = path.stat()
    key = (str(path), stat.st_size, stat.st_mtime_ns, kind)
    with _asset_lock(("upload", key)):
        if key not in _UPLOADS:
            _UPLOADS[key] = lumos.upload(path, kind)
        return dict(_UPLOADS[key])


# ---------------------------------------------------------------- what a take is given

def _who(s: dict) -> dict:
    """{cast id: how the prompt names the person}: the visible look, else the name."""
    return {c["id"]: c.get("look_zh") or c.get("name") or c["id"] for c in s.get("cast", [])}


def _ids(value) -> list[str]:
    return [value] if isinstance(value, str) else list(value or [])


def relay_sources(s: dict, shots: list[dict]) -> list[tuple[str, str, str]]:
    """(shot id, "end", role) of the earlier shots whose frames a take is given: the end of the shots named in
    `continue_from` ("continue"). A take with nothing else to show the model gets the end of the film's first shot
    for its look ("look"; the first shot, so takes never queue up one behind the other)."""
    order = s.get("shots", [])
    i = next(k for k, x in enumerate(order) if x["id"] == shots[0]["id"])
    taken = {x["id"] for x in shots}
    out = []
    for x in shots:
        for sid in _ids(x.get("continue_from")):
            if sid not in taken and all(sid != o[0] for o in out):
                out.append((sid, "end", "continue"))
    if not out and i and not own_images(s, shots):
        out.append((order[0]["id"], "end", "look"))
    return out


def own_images(s: dict, shots: list[dict]) -> bool:
    """Whether a take has images of its own: a character sheet of someone in it, its location's stage or a drawn
    reference image (a plate, master or keyframe)."""
    sheets = {c["id"] for c in s.get("cast", []) if c.get("asset")}
    return (any(w in sheets for x in shots for w in x.get("cast", [])) or stage.has_stage(s, shots[0].get("location"))
            or bool(stills.for_shots(s, shots)))


def reference_images(p: Project, s: dict, shots: list[dict], solo: bool = False) -> list[dict]:
    """A take's images in upload order, each {"path", "text" (what the prompt calls it), "kind", "shot"}: the
    character sheets of its people, the staging diagrams of its location, the drawn reference images of its shots
    (the plate, the staging and stage masters, the keyframes), the relay frames, and for a solo reshoot of a shot with
    no keyframe (`solo`) the opening of its current clip. Relay frames and openings are extracted only when the take
    is shot; one with no usable moment is left out then."""
    sheets = {c["id"]: c for c in s.get("cast", []) if c.get("asset")}
    names = _who(s)
    images = []
    for who in dict.fromkeys(w for x in shots for w in x.get("cast", [])):
        if who in sheets:
            c = sheets[who]
            images.append({"path": p.asset_path(c["asset"]), "kind": "sheet", "shot": None,
                           "text": f"{names[who]}（{c.get('name') or who}）的定妆照（三视图和脸部特写）："
                                   "脸、发型、体型和服装都照这张，图里手上拿的东西不用带"})
    location = shots[0].get("location")
    if stage.has_stage(s, location):
        images.append({"path": stage.path(p, location, stage.current(s, shots[0])), "kind": "stage", "shot": None,
                       "text": "这个地点的站位示意图（程序画的线框图，左半是俯视平面，右半是从主机位看过去）：只说明每个人"
                               "站在哪、朝哪边、门窗和主要道具在哪，左右以主机位为准；画面里不出现这张图的线条、色块和文字"})
        for k, x in enumerate(shots[:-1], 1):
            if x.get("stage"):
                images.append({"path": stage.path(p, location, x["id"]), "kind": "stage", "shot": None,
                               "text": f"镜头{k}之后的站位示意图（{x.get('changes', '')}），镜头{k + 1}起照这张"})
    drawn = stills.for_shots(s, shots)
    staged = any(stage.changes_before(s, x) or x.get("changes") for x in shots)
    for e in drawn:
        if e["kind"] == "prop":
            continue                                    # with the props below
        mine = [k for k, x in enumerate(shots, 1) if x["id"] in e["shots"]]
        since = f"，镜头{mine[0]}起照这张" if len(shots) > 1 and mine[0] > 1 else ""
        if e["kind"] == "plate":
            text = ("这个地点的空景：场地布局、陈设、光线和色调都照这张"
                    + ("" if not staged else "（只是开场的布局，后面的变化以状态母版为准）"
                       if any(d["kind"] == "stage" for d in drawn) else "（只是开场的布局，持久变化照镜头里写的画）"))
        elif e["kind"] == "master":
            text = (("这个地点开场时的站位母版" if staged else "这个地点的站位母版") + since
                    + "：每个人站在哪、朝哪边、谁高谁矮，门窗和主要道具在哪，光线和色调都照这张；这是从主机位看的大全景，"
                    "各镜头的景别和机位按镜头里写的来，只出现镜头里写到的人")
        elif e["kind"] == "stage":
            change = next(x["changes"] for x in s["shots"] if x["id"] == e["shot"])
            order = [x["id"] for x in shots]
            when = (f"镜头{order.index(e['shot']) + 1}之后" if e["shot"] in order
                    else "这段之前" if len(shots) > 1 else "这个镜头之前")
            text = (f"{when}的场景状态母版（{change.strip().rstrip('。')}）{since}：墙、家具、道具和人物的位置都以这张为准，"
                    "这个变化一直保持，不复原；这是从主机位看的大全景，各镜头的景别和机位按镜头里写的来，只出现镜头里写到的人")
        else:
            text = ((f"镜头{mine[0]}开头的画面" if len(shots) > 1 else "这个镜头开头的画面")
                    + "：构图、景别、机位、人物的位置和神情都照这张")
        images.append({"path": stills.path(p, e["id"]), "kind": "still", "shot": None, "still": e["id"],
                       "drawn": e["kind"], "text": text})
    for x in stills.props_of(s, shots):
        look_zh = f"（{x['look_zh'].strip().rstrip('。')}）" if x.get("look_zh") else ""
        image = {"path": stills.prop_image(p, x), "kind": "prop" if x.get("asset") else "still", "shot": None,
                 "text": f"道具「{x['name']}」{look_zh}的样子：每次出现都是同一件，样式、颜色、材质和新旧照这张；"
                         + (f"真实大小：{x['size'].strip().rstrip('。')}，每个镜头里都是这么大，近景里也不缩小；"
                            if x.get("size") else "大小、")
                         + "位置和角度按镜头里写的来，不照搬这张图的背景和排列"}
        images.append(image if x.get("asset") else {**image, "still": f"prop-{x['id']}", "drawn": "prop"})
    for sid, which, role in relay_sources(s, shots):
        images.append(_relay_image(p, s, sid, which, role, location))
    if solo and not any(e["kind"] == "key" for e in drawn):
        sid = shots[0]["id"]
        if p.path("clips", f"{sid}.mp4").exists():
            images.append({"path": p.path("clips", f"{sid}.first.png"), "kind": "opening", "shot": sid,
                           "text": "这个镜头上一版的开头画面：构图、景别和人物位置照这张"})
    return images


def image_count(s: dict, shots: list[dict], drawn: list[dict] | None = None) -> int:
    """How many images reference_images gives a take of these shots (a solo reshoot's old opening aside), from the
    script alone. `drawn` is stills.entries(s), when the caller has it."""
    ids = {x["id"] for x in shots}
    sheets = {c["id"] for c in s.get("cast", []) if c.get("asset")}
    diagrams = 1 + sum(bool(x.get("stage")) for x in shots[:-1]) if stage.has_stage(s, shots[0].get("location")) else 0
    return (len(sheets.intersection(w for x in shots for w in x.get("cast", []))) + diagrams
            + sum(bool(ids.intersection(e["shots"])) for e in (stills.entries(s) if drawn is None else drawn))
            + sum(bool(x.get("asset")) for x in stills.props_of(s, shots)) + len(relay_sources(s, shots)))


def _relay_image(p: Project, s: dict, sid: str, which: str, role: str, location: str | None) -> dict:
    """A relay frame of a take at `location` and what the prompt calls it."""
    x = next(x for x in s.get("shots", []) if x["id"] == sid)
    here = x.get("location") == location
    text = {"continue": "前面一个镜头结束时的画面：人物的衣着、手里的东西和状态照这张接上" if here else
                        "前面另一个地点的镜头结束时的画面：只接人物的衣着、手里和身边带着的东西（颜色、样式、新旧都照这张），"
                        "背景、陈设和光线按这个地点来，不照搬",
            "look": "前一个镜头的画面：只参考画风、色调和质感，" + ("" if here and location else "不是这个地点，")
                    + "里面的人和东西不要照搬"}[role]
    return {"path": relay_path(p, sid, which), "kind": "relay", "shot": sid, "which": which, "text": text}


def look_fallback(p: Project, s: dict, shots: list[dict], planned: list[dict]) -> list[dict]:
    """For a take left with no image once its relay frames and opening are extracted: the end of the film's first
    shot, for the look ("look"), when that shot is not in the take, was not among its images and has a clip."""
    first = s["shots"][0]["id"]
    if (first in {x["id"] for x in shots} or not p.path("clips", f"{first}.mp4").exists()
            or any(i["kind"] == "relay" and (i["shot"], i["which"]) == (first, "end") for i in planned)):
        return []
    return [_relay_image(p, s, first, "end", "look", shots[0].get("location"))]


def reference_legend(images: list[dict]) -> str:
    if not images:
        return ""
    kinds = {i["kind"] for i in images}
    tail = []
    if "sheet" in kinds:
        tail.append("人物的脸、发型、体型和服装全程照定妆照，不换衣服")
    if any(i["kind"] == "still" and i["drawn"] != "prop" for i in images):
        tail.append("画出来的参考图（空景、母版、开头画面）是同一部片的设定，场地、光线、色调和道具都照它们保持一致，"
                    "画面质感按真实电影实拍，不照搬参考图的锐度")
    if kinds & {"relay", "opening"}:
        tail.append("这些画面来自同一部片，画风和光线保持一致")
    return "；".join(f"图{n}是{i['text']}" for n, i in enumerate(images, 1)) + "。" + "，".join(tail) + (
        "。" if tail else "")


def relay_path(p: Project, sid: str, which: str) -> Path:
    return p.path("clips", "relay", f"{sid}-{which}.png")


def _record(p: Project, sid: str) -> dict:
    """The shot's picture-review record (look.prepare: measured once per clip version and inputs)."""
    return look.prepare(p, next(x for x in p.script()["shots"] if x["id"] == sid))


def _moments(p: Project, sid: str, which: str, clip: Path, rec: dict | None = None) -> list[float]:
    """Times for a still of the clip, best first. A relay frame comes from the longest stretch between any cuts the
    model made inside the shot (its last moving moment), then from the other stretches; an opening
    from the start. Moments the picture review (`rec`) flagged as not to be copied (drawn text, black, a flash, a
    still picture) are left out; doubtful ones (an extra or unknown face, a freeze, text on someone) come last. No
    time is past a stretch's last frame (a cut starts the next composition, and at the clip's end there is none)."""
    stats = media.motion_stats(clip)
    step = 1 / stats["fps"]
    a, b = stats["start"], max(stats["start"] + 0.05, stats["end"])
    bounds = [a] + [c for c in stats["cuts"] if a < c < b] + [b]
    stretches = sorted(zip(bounds, bounds[1:]), key=lambda ab: ab[0] - ab[1]) if which != "first" else \
        list(zip(bounds, bounds[1:]))
    rec = _record(p, sid) if rec is None else rec
    avoid, doubt = look.spans(rec, look.AVOID, pad=0.15), look.spans(rec, look.DOUBT, pad=0.15)
    good, fair = [], []
    for lo, hi in stretches:
        last = max(lo, hi - step)                                   # the stretch's last frame
        if hi - lo > 6 * step:
            lo, hi = lo + 2 * step, hi - 2 * step                   # off the frames next to a cut
        hi = min(hi, last)
        n = max(1, int((hi - lo) / (2 * step)))
        grid = [lo + k * (hi - lo) / n for k in range(n + 1)]
        if which == "end":
            grid = [t for t in reversed(grid) if t <= hi - 0.15] or [hi]
        else:
            grid = [t for t in grid if t >= lo + 0.08] or [lo]
        for t in grid:
            t = min(round(t, 3), math.floor(last * 1000) / 1000)   # rounding never steps past the last frame
            if not any(x <= t <= y for x, y in avoid):
                (fair if any(x <= t <= y for x, y in doubt) else good).append(t)
    return good + fair


class NoFrame(RuntimeError):
    """FFmpeg wrote no frame at the time asked for."""


def _grab(clip: Path, t: float, dst: Path) -> None:
    """Write the clip's frame at t seconds to dst; NoFrame when FFmpeg writes none (at or past the last frame)."""
    dst.unlink(missing_ok=True)
    media.run([media.FFMPEG, "-v", "error", "-y", "-ss", f"{t:.3f}", "-i", clip, "-frames:v", "1", "-update", "1",
               dst])
    if not dst.exists():
        raise NoFrame(f"{clip}: FFmpeg wrote no frame at {t:.3f}s (at or past the clip's last frame)")


def _drawn_text(path: Path) -> bool:
    """A still with a line of white text low in the middle: a subtitle the picture review missed. Raises when the
    detector cannot run."""
    from boomer.drama import faces, glyphs
    image = stills._scaled(faces.read_image(path))
    h, w = image.shape[:2]
    return any(f["score"] >= glyphs.SURE and glyphs.subtitle_like(f["box"], w, h) and glyphs.white(image, f["box"])
               for f in glyphs.detect(image))


def _pick(clip: Path, times: list[float], dst: Path) -> dict:
    """Extract to dst the first of the best RELAY_TRIES candidates that FFmpeg can grab and that has no drawn text in
    it (an end or opening still stays next to the moment asked for: one from seconds earlier could show the place
    before the shot's change).
    {"t": its time, or None when there is none, "check": the drawn-text check ("on", "off" with
    VIDEO_BOOMER_VISION=0, or "failed: <error>", when it could not run and the frame is taken unchecked), and for
    None "why"}. dst is left untouched when the frame is the same, and as it was when there is none."""
    check = "off" if os.environ.get("VIDEO_BOOMER_VISION", "1") == "0" else "on"
    still = dst.with_name(f"{dst.stem}.{os.getpid()}.{threading.get_ident()}.tmp.png")
    tried = texted = 0
    try:
        for t in times[:RELAY_TRIES]:
            tried += 1
            try:
                _grab(clip, t, still)
            except NoFrame:
                continue
            if check == "on":
                try:
                    if _drawn_text(still):
                        texted += 1
                        continue
                except Exception as error:      # the frame goes unchecked; the note asks for a new pick next time
                    check = f"failed: {type(error).__name__}: {error}"
            if dst.exists() and _content(dst) == _content(still):
                still.unlink()
            else:
                still.replace(dst)
            return {"t": t, "check": check}
    finally:
        still.unlink(missing_ok=True)
    if not tried:
        why = "没有能照搬的时刻"
    elif texted == tried:
        why = f"试抽的 {tried} 帧底部都有字幕"
    else:
        why = f"试抽的 {tried} 个时刻{f'有 {texted} 帧底部有字幕，其余' if texted else ''}抽不出画面"
    return {"t": None, "check": check, "why": why}


def _flagged(rec: dict) -> str:
    """Why no moment of a shot may be copied: the picture review's hints that cover it."""
    kinds = dict.fromkeys(AVOID_ZH.get(h["kind"], h["kind"]) for h in rec.get("hints", []) if h["kind"] in look.AVOID)
    return f"看片提示的{'、'.join(kinds)}占满了整镜" if kinds else "没有能照搬的时刻"


def relay_frame(p: Project, sid: str, which: str) -> tuple[Path | None, str]:
    """(a still of the shot's clip, the clip's content hash): its last moving moment ("end"),
    from a moment fit to be copied (`_moments`); None when the shot has no such moment. Kept while the clip and the
    basis of the pick are unchanged (the picture review's state of detection and the stretches it flagged) and the
    drawn-text check ran (or failed again in this run, its models already failing), or while a pick made with
    detection on meets a review that now has none (detection turned
    off or failing: picking blind could take the subtitle frame detection avoided); one take extracts it while
    others that need the same frame wait."""
    clip = p.path("clips", f"{sid}.mp4")
    if not clip.exists():
        raise FileNotFoundError(f"{sid} 还没有片段：后面的片段要接它的画面，先拍它所在的组")
    dst = relay_path(p, sid, which)
    note = dst.with_suffix(".json")
    dst.parent.mkdir(parents=True, exist_ok=True)
    with _asset_lock(("relay", str(dst))), file_lock(dst.with_suffix(".lock")):
        source = _content(clip)
        rec = _record(p, sid)
        basis = {"vision": rec.get("inputs", {}).get("vision"),
                 "spans": [list(x) for x in look.spans(rec, look.AVOID | look.DOUBT)]}
        old = read(note, {})
        kept = old.get("source") == source and old.get("pick") == RELAY_PICK and (old.get("t") is None or dst.exists())
        informed = (old.get("basis") or {}).get("vision") is True and old.get("check") == "on"
        failed = str(old.get("check", "")).startswith("failed") and bool(faces._FAILED)   # ... and still failing this run
        if kept and ((old.get("basis") == basis and (old.get("check") in ("on", "off") or failed))
                     or (informed and basis["vision"] is not True)):
            return (dst if old.get("t") is not None else None), source
        times = _moments(p, sid, which, clip, rec)
        picked = _pick(clip, times, dst)
        if picked["t"] is None:
            dst.unlink(missing_ok=True)
            if not times:
                picked["why"] = _flagged(rec)
        if picked["check"].startswith("failed"):
            _log(f"{p.name} {sid}: 接力帧的字幕检查没运行（{picked['check'][8:]}），这次先不查，下次重新抽")
        write(note, {"source": source, "pick": RELAY_PICK, "basis": basis, **picked})
        return (dst if picked["t"] is not None else None), source


def _relay_why(p: Project, sid: str, which: str) -> str:
    """Why a relay frame was left out, as its note says."""
    return read(relay_path(p, sid, which).with_suffix(".json"), {}).get("why") or "没有能照搬的时刻"


def opening_frame(p: Project, sid: str) -> Path | None:
    """The opening of the shot's current clip as a still (clips/<shot>.first.png): a solo reshoot starts from it
    and keeps the people, costumes, props and staging its take gave the shot. Taken from the first moment fit to be
    copied; None when there is none."""
    clip = p.path("clips", f"{sid}.mp4")
    dst = p.path("clips", f"{sid}.first.png")
    with _asset_lock(("opening", str(dst))):
        picked = _pick(clip, _moments(p, sid, "first", clip), dst)
        if picked["check"].startswith("failed"):
            _log(f"{p.name} {sid}: 开头画面的字幕检查没运行（{picked['check'][8:]}），这次先不查")
        if picked["t"] is None:
            dst.unlink(missing_ok=True)
            return None
        return dst


def materialize(p: Project, images: list[dict]) -> list[dict]:
    """Extract the relay frames and openings of a take that is about to be shot; returns the images that could be
    made (each relay frame with the content hash of the clip it came from)."""
    out = []
    for i in images:
        if i["kind"] == "relay":
            path, source = relay_frame(p, i["shot"], i["which"])
            if path is None:
                _log(f"{p.name} {i['shot']}: 整镜没有能接的干净画面（{_relay_why(p, i['shot'], i['which'])}），"
                     "这条不带它的接力帧")
                continue
            i = dict(i, source=source)
        elif i["kind"] == "opening" and opening_frame(p, i["shot"]) is None:
            _log(f"{p.name} {i['shot']}: 上一版开头没有能用的干净画面，这次重拍不带开头画面")
            continue
        out.append(i)
    return out


# ---------------------------------------------------------------- prompts

def _spoken_seconds(shot: dict) -> float:
    return sum(creative.chars(d["line"]) for d in shot.get("dialogue", [])) / 4.0


def gen_seconds(shot: dict) -> int:
    """A solo take gets a beat after the action. An explicit duration takes precedence."""
    if shot.get("gen_seconds"):
        return int(shot["gen_seconds"])
    planned = math.ceil(max(float(shot.get("seconds", 2.5)), _spoken_seconds(shot)))
    return max(GEN_MIN_SECONDS, planned + 1 if planned < GEN_MAX_SECONDS else planned)


def _style_tail(s: dict, shots: list[dict], aspect: str) -> str:
    parts = ["写实真人短剧，动作连贯，保留现场环境音。", REAL_TIME, SCALE, NO_TEXT]
    if aspect == "9:16":
        parts.append(VERTICAL_SAFE)
    if any(x.get("cast") for x in shots):
        parts.append("表情、眼神和手势跟着情绪变化，听的人自然反应。")
    if any(x.get("dialogue") for x in shots):
        parts.append("普通话同期声，口型同步，对话紧凑清楚；台词只出声音，画面上不打字幕。")
        if len(shots) > 1:
            parts.append("每句台词在所属镜头内说完。")
        if any(d.get("at") for x in shots for d in x.get("dialogue", [])):
            parts.append("每句在标注的时间开口，镜头一直不切，用推拉摇移跟着画面里说话的人"
                         + ("，说画外音的人始终不入画，镜头不去找他。" if any(
                             creative.off_screen(x, d) for x in shots for d in x.get("dialogue", [])) else "。"))
    else:
        parts.append("全程无台词。")
    return "".join(parts)


def voice_note(s: dict, shots: list[dict]) -> str:
    """Use only the voices of the characters speaking in this take."""
    cast = {c["id"]: c for c in s.get("cast", [])}
    speakers = dict.fromkeys(d.get("who") for x in shots for d in x.get("dialogue", []))
    voices = [f"{c.get('look_zh') or c.get('name') or who}用{c['voice']}"
              for who in speakers if (c := cast.get(who, {})).get("voice")]
    return "；".join(voices) + "，全段保持各自的声线。" if voices else ""


def shot_action(s: dict, shot: dict) -> str:
    """The shot's action, its lines (written once, here) and what it must leave behind."""
    names = _who(s)
    parts = [f"本镜拍清楚{shot['must_show']}。" if shot.get("must_show") else "", shot.get("video_prompt", "")]
    for d in shot.get("dialogue", []):
        who = names.get(d.get("who")) or d.get("speaker") or "画面中的人"
        when = f"{d['at'][0]:g}–{d['at'][1]:g}秒，" if d.get("at") else ""
        if creative.off_screen(shot, d):
            parts.append(f"{when}{who}在画外{d.get('emotion', '')}说（画外音：只出声音，人不入画，画面里的人不对这句口型）："
                         f"“{d['line']}”")
        else:
            parts.append(f"{when}{who}{d.get('emotion', '')}说：“{d['line']}”")
    for field, label in (("background", "背景"), ("acting", "表演"), ("end_state", "结束时"),
                         ("changes", "本镜造成的持久变化，之后一直保持，不复原")):
        if shot.get(field):
            parts.append(f"{label}：{shot[field]}")
    return " ".join(filter(None, parts))


def take_prompt(p: Project, s: dict, shots: list[dict], images: list[dict] | None = None) -> str:
    """The prompt of one take: the images, the place, the voices and the staging first, then each shot with its time,
    size, move, action and lines."""
    images = reference_images(p, s, shots) if images is None else images
    total, spans = group_timing(shots)
    loc = stage.location_of(s, shots[0].get("location"))
    head = []
    if len(shots) > 1:
        head.append(f"{total} 秒连续短剧，共 {len(shots)} 镜，按标注时间硬切。"
                    "同一场景连续拍摄，机位变化时人物站位、衣着、光线和道具状态接得上。")
    head.append(reference_legend(images))
    if loc.get("place"):
        head.append(f"地点：{loc['place']}")
    if s.get("style"):
        head.append(f"画面风格：{s['style']}")
    head.append(voice_note(s, shots))
    prior = stage.changes_before(s, shots[0])
    inside = [(k, x["changes"]) for k, x in enumerate(shots, 1) if x.get("changes")]
    if loc.get("blocking") and any(x.get("cast") for x in shots):
        head.append(f"{'开场站位' if prior or inside else '固定站位'}（左右以主机位为准，反打只换机位不换人的位置）："
                    f"{loc['blocking']}")
    if prior or inside:
        head.append("持久变化：变化一旦发生就一直保持，后面的镜头不复原，切回全景也一样。"
                    + "".join(f"这段开始前已经{text.rstrip('。')}。" for _, text in prior)
                    + "".join(f"镜头{k}结束时{text.rstrip('。')}" + (f"，镜头{k + 1}起保持。" if k < len(shots) else "。")
                              for k, text in inside if len(shots) > 1))
    head += _before(s, shots)
    if loc.get("background_motion") and not all(x.get("background") for x in shots):
        head.append(f"这个地点的背景：{loc['background_motion']}")
    body = []
    for k, (x, (a, b)) in enumerate(zip(shots, spans), 1):
        size = "，".join(filter(None, [x.get("shot", ""), f"运镜：{x['camera']}" if x.get("camera") else ""]))
        lead = f"镜头{k}（{a:g}–{b:g}秒）：" if len(shots) > 1 else ""
        body.append(f"{lead}{size}。{_ended(shot_action(s, x))}{in_frame(s, x)}")
    return "\n".join(filter(None, head + body + [_style_tail(s, shots, p.brief["aspect"])]))


def _before(s: dict, shots: list[dict]) -> list[str]:
    """How the shot before a take at its location ended, and the shots it continues from: a take is generated on its
    own and knows nothing of them (inside a take the model sees its own previous shot)."""
    order = s.get("shots", [])
    k = next((k for k, x in enumerate(order) if x["id"] == shots[0]["id"]), 0)
    here = [x for x in order[:k] if x.get("location") and x.get("location") == shots[0].get("location")]
    ids = [here[-1]["id"]] if here else []
    ids += [i for i in _ids(shots[0].get("continue_from")) if i not in ids]
    ends = [x["end_state"].strip().rstrip("。") for x in order[:k] if x["id"] in ids and x.get("end_state")]
    return [f"这段开始前：{'；'.join(ends)}。手里的东西、衣着和人物状态从这里接着来，除非镜头里写了变化。"] if ends else []


def _ended(text: str) -> str:
    """The text closed as a sentence, so what follows does not run into it."""
    text = text.rstrip()
    return text if not text or text[-1] in "。！？；…”」）)!?." else text + "。"


def in_frame(s: dict, shot: dict) -> str:
    """Who stays out of the frame: the people standing at the location (its stage) whom the shot does not show,
    everyone there for a shot with no cast."""
    if not stage.has_stage(s, shot.get("location")):
        return ""
    cast = shot.get("cast") or []
    names = _who(s)
    here = [m["who"] for m in stage.marks_at(s, shot) if m.get("who")]
    away = [w for w in here if w not in cast]
    if not away:
        return ""
    gone = "、".join(names.get(w, w) for w in away)
    if not cast:            # the shot may still show people without a sheet (a crowd, passers-by)
        return f"本镜画面里不出现{gone}（在画外，不入画）。"
    return f"本镜画面里只有{'、'.join(names.get(w, w) for w in cast)}，{gone}在画外，不入画。"


def shot_window(shot: dict) -> float:
    """Space for a grouped shot's dialogue and action, with an optional explicit window."""
    if shot.get("window"):
        return float(shot["window"])
    return round(max(1.5, float(shot.get("seconds", 2.5)), _spoken_seconds(shot) + 0.7), 2)


def one_take(shot: dict) -> bool:
    """A shot whose lines carry their own times (`at`) is a one-take: it is generated alone, never cut."""
    return any(d.get("at") for d in shot.get("dialogue", []))


def clip_groups(s: dict) -> list[dict]:
    """[{"id", "shots": [shot dicts]}] in script order. The script may list them itself
    ("clip_groups": [["S01", "S02"], {"shots": ["S03", "S04"]}, ...]; unlisted shots go alone);
    otherwise consecutive shots in the same location join up to GROUP_MAX_SECONDS and MAX_IMAGES
    reference images. A shot with "solo": true or timed lines (one_take) is generated alone."""
    shots = s.get("shots", [])
    by_id = {x["id"]: x for x in shots}
    groups = []
    if s.get("clip_groups"):
        listed = {}
        for g in s["clip_groups"]:
            ids = list(g) if isinstance(g, list) else list(g.get("shots", []))
            for sid in ids:
                listed[sid] = tuple(ids)
        seen = set()
        for x in shots:
            ids = listed.get(x["id"], (x["id"],))
            if ids in seen:
                continue
            seen.add(ids)
            groups.append({"shots": [by_id[i] for i in ids]})
    else:
        drawn = stills.entries(s)
        for x in shots:
            alone = bool(x.get("solo")) or one_take(x)
            g = groups[-1] if groups else None
            if (g and not alone and not g["alone"] and x.get("location") == g["shots"][0].get("location")
                    and sum(map(shot_window, g["shots"])) + shot_window(x) <= GROUP_MAX_SECONDS
                    and image_count(s, g["shots"] + [x], drawn) <= MAX_IMAGES):
                g["shots"].append(x)
            else:
                groups.append({"shots": [x], "alone": alone})
    for g in groups:
        g.pop("alone", None)
        ids = [x["id"] for x in g["shots"]]
        g["id"] = ids[0] if len(ids) == 1 else f"{ids[0]}-{ids[-1]}"
    return groups


def group_timing(shots: list[dict]) -> tuple[int, list[tuple[float, float]]]:
    """The generation length in whole seconds and each shot's (start, end)."""
    if len(shots) == 1:
        seconds = gen_seconds(shots[0])
        return seconds, [(0, seconds)]
    windows = [shot_window(x) for x in shots]
    total = max(GEN_MIN_SECONDS, math.ceil(sum(windows) - 1e-6))
    scale = total / sum(windows)
    spans, t = [], 0.0
    for w in windows:
        spans.append((round(t, 2), round(t + w * scale, 2)))
        t += w * scale
    return total, spans


def group_problems(s: dict) -> list[str]:
    """Clip groups that cannot work: unknown or out-of-order shots, two locations, too long for one generation."""
    problems, order = [], [x["id"] for x in s.get("shots", [])]
    seen = set()
    for g in s.get("clip_groups") or []:
        ids = list(g) if isinstance(g, list) else list(g.get("shots", []))
        if not ids:
            problems.append("empty clip group")
            continue
        if isinstance(g, dict) and set(g) - {"shots"}:
            problems.append(f"clip group {ids}: unknown fields {sorted(set(g) - {'shots'})}")
        if seen.intersection(ids) or len(set(ids)) != len(ids):
            problems.append(f"clip group {ids}: shot listed twice")
        seen.update(ids)
        if any(i not in order for i in ids):
            problems.append(f"clip group {ids}: unknown shot")
            continue
        timed = [i for i in ids if one_take(next(x for x in s["shots"] if x["id"] == i))]
        if timed and len(ids) > 1:
            problems.append(f"clip group {ids}: {', '.join(timed)} has timed lines (at), a one-take shot; shoot it alone")
        k = [order.index(i) for i in ids]
        if k != list(range(k[0], k[0] + len(k))):
            problems.append(f"clip group {ids}: shots must be consecutive and in script order")
    for g in clip_groups(s) if not problems else []:
        total, _ = group_timing(g["shots"])
        if len({x.get("location") for x in g["shots"]}) > 1:
            problems.append(f"clip group {g['id']}: more than one location")
        limit = GROUP_MAX_SECONDS if len(g["shots"]) > 1 else GEN_MAX_SECONDS
        if total > limit:
            problems.append(f"clip group {g['id']}: {total}s exceeds the {limit}s limit")
    return problems


def take_problems(p: Project, s: dict) -> list[str]:
    """Takes Magi-2 would refuse: more than 10 images, a prompt over 15000 characters, or nothing to show it."""
    out = []
    for g in clip_groups(s):
        images = reference_images(p, s, g["shots"])
        if len(images) > MAX_IMAGES:
            out.append(f"{g['id']}: {len(images)} reference images, Magi-2 takes at most {MAX_IMAGES} -- split it")
        if not images:
            out.append(f"{g['id']}: no reference image (the first take of the film with nobody's character sheet, no "
                       f"stage and no place to draw a plate from): give its location a place or a stage, or cast someone "
                       f"with a sheet")
        length = len(take_prompt(p, s, g["shots"], images))
        if length > MAX_PROMPT:
            out.append(f"{g['id']}: the prompt has {length} characters, Magi-2 takes {MAX_PROMPT} -- split the take")
    return out


def waits_for(s: dict, takes: list[dict], g: dict) -> list[str]:
    """The ids of the takes in `takes` whose frames take `g` is given (it is shot after them)."""
    owner = {x["id"]: t["id"] for t in takes for x in t["shots"]}
    sources = [sid for sid, _, _ in relay_sources(s, g["shots"])]
    return list(dict.fromkeys(owner[sid] for sid in sources if sid in owner and owner[sid] != g["id"]))


TAKE_MINUTES = 5           # about how long one Magi-2 take of up to 18 s takes to come back


def plan_notes(s: dict, takes: list[dict]) -> list[str]:
    """How long the takes keep each other waiting, and neighbouring takes at one location that fit one generation
    (one take instead of two: no wait, and the place stays the same)."""
    depth: dict[str, int] = {}
    for g in takes:
        depth[g["id"]] = 1 + max((depth.get(w, 0) for w in waits_for(s, takes, g)), default=0)
    out = []
    longest = max(depth.values(), default=0)
    if longest > 1:
        chain = [g["id"] for g in takes if depth[g["id"]] == longest][0]
        out.append(f"最长要一条接一条拍 {longest} 轮（到 {chain}，约 {longest * TAKE_MINUTES} 分钟）")
    for a, b in zip(takes, takes[1:]):
        shots = a["shots"] + b["shots"]
        alone = [x for x in shots if x.get("solo") or one_take(x)]
        if (not alone and len({x.get("location") for x in shots}) == 1
                and group_timing(shots)[0] <= GROUP_MAX_SECONDS and image_count(s, shots) <= MAX_IMAGES
                and b["id"] in depth and a["id"] in waits_for(s, takes, b)):
            out.append(f"{a['id']} 和 {b['id']} 同一地点，合起来 {group_timing(shots)[0]}s，能并成一条（少等一轮）")
    return out


def stale(p: Project, s: dict) -> list[str]:
    """Takes behind the current clips that were shot from relay frames of a clip replaced since. A shot cut out of
    a group take has its group's references, any other its own (takes.refs_path)."""
    shot_from: dict[str, tuple[Path, list[dict]]] = {}
    for x in s.get("shots", []):
        if not p.path("clips", f"{x['id']}.mp4").exists():
            continue
        refs = takes.refs_path(p, x["id"])
        take = refs.name.removesuffix(".refs.json")
        shot_from.setdefault(take, (refs, []))[1].append(x)
    by_id = {st["id"]: st for st in stills.entries(s)}
    known: dict[str, tuple[bool, str]] = {}

    def status(sid: str) -> tuple[bool, str]:
        if sid not in known:
            known[sid] = stills.status(p, s, by_id[sid])
        return known[sid]

    out = []
    for take, (refs, shots) in shot_from.items():
        given = read(refs, {})
        for sid, digest in given.get("relay", {}).items():
            clip = p.path("clips", f"{sid}.mp4")
            if clip.exists() and _content(clip) != digest:
                out.append(f"{take}: 接的是 {sid} 的旧画面（{sid} 已换片），看是否还接得上，不行就重拍")
        used = given.get("stills", {})
        for sid, digest in used.items():
            if sid not in by_id:                    # no longer in the script
                continue
            ready, why = status(sid)
            if not ready:
                out.append(f"{take}: 用的参考图 {sid} 现在不能用（{why}），重新生成、认可后看这一条是否还合适，不行就重拍")
            elif _content(stills.path(p, sid)) != digest:
                out.append(f"{take}: 用的是参考图 {sid} 的旧版（已重新生成），看是否还合适，不行就重拍")
        for st in stills.for_shots(s, shots):       # asked for after the take was shot
            if st["id"] not in used and status(st["id"])[0]:
                given_to = [x["id"] for x in shots if x["id"] in st["shots"]]
                out.append(f"{take}: 拍的时候还没有参考图 {st['id']}（给 {'、'.join(given_to)}），看是否要重拍")
    return out


SPLIT_MISS = 5.0      # seconds of shot-length error a planned cut with no hard cut costs when a group is split: a miss
                      # also leaves a real hard cut inside a shot, so it must cost more than a shot running ~2 s long
                      # (whose drift the last shot then absorbs too)


def align_cuts(peaks: list[int], lengths: list[float], fps: float, n_frames: int) -> list[tuple[int, bool]]:
    """The frame of each cut between the shots of a group take, and whether it is a hard cut found there: the
    in-order choice of hard cuts that keeps every shot closest to its planned length (a cut with no hard cut costs
    SPLIT_MISS seconds and goes one planned length after the previous cut). Lengths are compared, not times, so a
    shot that ran long carries the later cuts with it; matching each cut to the nearest planned time took the next
    shot's cut for its own once a shot ran 2 s long. Hard cuts left over are cuts inside a shot."""
    states = {0: (0.0, [])}             # frame of the latest cut -> (cost so far, [(frame, found)])
    for k, length in enumerate(lengths[:-1]):
        last = n_frames - (len(lengths) - 1 - k)        # leave a frame for each remaining shot
        nxt: dict[int, tuple[float, list]] = {}
        for at, (cost, path) in states.items():
            want = at + length * fps
            options = [(i, abs(i - want) / fps, True) for i in peaks if at < i <= last]
            options.append((max(at + 1, min(last, round(want))), SPLIT_MISS, False))
            for i, c, found in options:
                if i not in nxt or cost + c < nxt[i][0]:
                    nxt[i] = (cost + c, path + [(i, found)])
        states = nxt
    end = lambda at: states[at][0] + abs(n_frames - at - lengths[-1] * fps) / fps
    return states[min(states, key=end)][1]


def split_group(p: Project, g: dict, src: Path) -> dict:
    """Cut a group clip into clips/<shot>.mp4 at its hard cuts (frame-difference spikes), matched to the planned
    shot lengths in order (align_cuts). Each shot gets clips/<shot>.src.json; a cut with no hard cut is reported."""
    shots = g["shots"]
    total, spans = group_timing(shots)
    fps = media.fps(src)
    diffs = media.motion(src)
    n_frames = len(diffs)
    peaks = media.cut_peaks(diffs)
    if n_frames < len(shots):
        raise ValueError(f"{g['id']}: only {n_frames} frames for {len(shots)} shots")
    cuts, report = [0], []
    for k, (i, found) in enumerate(align_cuts(peaks, [b - a for a, b in spans], fps, n_frames), 1):
        a = spans[k][0]
        if found:
            report.append({"cut": k, "planned": a, "found": round(i / fps, 3), "diff": round(diffs[i], 1)})
        else:
            report.append({"cut": k, "planned": a, "found": None})
            _log(f"{p.name} {g['id']}: no hard cut for the cut before {shots[k]['id']} (planned {a:.2f}s); "
                 f"split at {i / fps:.2f}s -- check it")
        cuts.append(i)
    cuts.append(n_frames)
    extra = [round(i / fps, 2) for i in peaks if all(abs(i - c) > 2 for c in cuts[1:-1])]
    if extra:
        _log(f"{p.name} {g['id']}: extra cuts inside the clip at {extra}s -- check the shot sheets")

    def cut(k: int, x: dict) -> None:
        dst = p.path("clips", f"{x['id']}.mp4")
        a, b = cuts[k], cuts[k + 1]
        tmp = dst.with_suffix(".cut.mp4")
        # an intermediate (the final cut re-encodes it): visually lossless CRF 12, fast preset
        media.run([media.FFMPEG, "-v", "error", "-y", "-i", src,
                   "-vf", f"trim=start_frame={a}:end_frame={b},setpts=PTS-STARTPTS",
                   "-af", f"atrim=start={a / fps:.4f}:end={b / fps:.4f},asetpts=PTS-STARTPTS",
                   "-r", f"{fps:g}", "-c:v", "libx264", "-crf", "12", "-preset", "veryfast", "-pix_fmt", "yuv420p",
                   "-c:a", "aac", "-b:a", "192k", tmp])
        takes.keep(p, x["id"])
        tmp.replace(dst)
        _discard_review(dst)
        write(p.path("clips", f"{x['id']}.src.json"), {"group": g["id"], "index": k, "of": len(shots),
                                                        "start": round(a / fps, 3), "end": round(b / fps, 3)})
    with cf.ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(cut, range(len(shots)), shots))
    info = {"id": g["id"], "shots": [x["id"] for x in shots], "seconds": total, "planned": spans,
            "cuts": report, "extra_cuts": extra}
    write(p.path("clips", "groups", f"{g['id']}.json"), info)
    return info


def _discard_review(clip: Path) -> None:
    """Called only after a successful replacement, including when local review is deferred."""
    for suffix in takes.REVIEW:
        clip.with_suffix(suffix).unlink(missing_ok=True)


# ---------------------------------------------------------------- shooting

def _selected_groups(p: Project, s: dict, only: list[str] | None, solo: bool) -> list[dict]:
    groups = [{"id": x["id"], "shots": [x]} for x in s["shots"]] if solo else clip_groups(s)
    selected = set(only or [])
    return [g for g in groups if not selected or any(x["id"] in selected for x in g["shots"])]


def clips_many(projects: list[Project], only: list[str] | None = None, force: bool = False, workers: int = 0,
               solo: bool = False, check: bool = True, fresh: bool = False) -> dict:
    """Shoot the selected takes of several projects from one queue. A take given relay frames waits for the takes
    they come from (when those are shot in this run) without taking one of the `workers` generation slots; every
    other take starts at once (workers=0: no cap, Lumos has none). `fresh`: a solo reshoot is not given the old
    clip's opening. Listening and picture prep starts as soon as each take lands, including cached takes.
    Returns {project folder: {take id or "qa:<shot>": result or Exception}}."""
    plans = []
    for p in projects:
        s = p.script()
        p.path("clips", "groups").mkdir(parents=True, exist_ok=True)
        stage.draw_all(p, s)
        plans.append((p, s, _selected_groups(p, s, only, solo)))
    owner = {}

    def name(p: Project, key: str) -> str:
        label = f"{p.name}/{key}" if len(projects) > 1 else key
        owner[label] = (p, key)
        return label

    qa_futures, qa_lock = {}, threading.Lock()
    gate = threading.BoundedSemaphore(workers) if workers else contextlib.nullcontext()

    def shoot(p: Project, s: dict, g: dict, waits: list[tuple[str, cf.Future]], source: bool):
        result = None
        if force or any(not p.path("clips", f"{x['id']}.mp4").exists() for x in g["shots"]):
            if any(not future.done() for _, future in waits):
                _log(f"{p.name} {g['id']}: waiting for {', '.join(k for k, _ in waits)} (relay frames)")
            for key, future in waits:
                try:
                    future.result()
                except Exception as error:
                    raise RuntimeError(f"{g['id']} 要接 {key} 的画面，{key} 没拍成，未提交：{error}") from None
            with gate:                          # only the generation itself takes a slot
                result = _shoot(p, s, g, force, poll=LUMOS_POLL_SOURCE if source else LUMOS_POLL,
                                opening=not fresh)
        if check:
            with qa_lock:
                for x in g["shots"]:
                    qa_futures[qa_pool.submit(qa_one, p, x)] = name(p, f"qa:{x['id']}")
        return result

    total = sum(len(groups) for _, _, groups in plans)
    with cf.ThreadPoolExecutor(max_workers=QA_WORKERS) as qa_pool:
        with cf.ThreadPoolExecutor(max_workers=max(1, total)) as pool:
            jobs, futures = {}, {}
            for p, s, groups in plans:                  # script order: a take's sources are submitted before it
                needed = {key for g in groups for key in waits_for(s, groups, g)}
                for g in groups:
                    waits = [(key, futures[(p.dir, key)]) for key in waits_for(s, groups, g)]
                    future = pool.submit(shoot, p, s, g, waits, g["id"] in needed)
                    futures[(p.dir, g["id"])] = future
                    jobs[future] = name(p, g["id"])
            results = _gather(jobs)
    results.update(_gather(qa_futures))
    out = {p.dir: {} for p in projects}
    for label, result in results.items():
        p, key = owner[label]
        if result is not None:
            out[p.dir][key] = result
    for p, s, _ in plans:
        for note in stale(p, s):
            _log(f"{p.name} warning: {note}")
    return out


def clips(p: Project, only: list[str] | None = None, force: bool = False, workers: int = 0, solo: bool = False,
          check: bool = True, fresh: bool = False) -> dict:
    """One project's clips_many."""
    return clips_many([p], only, force, workers, solo, check, fresh)[p.dir]


def _shoot(p: Project, s: dict, g: dict, force: bool, poll: float = LUMOS_POLL, opening: bool = True) -> Path | dict:
    """Submit a single shot or a timed group with the same resume and download semantics. A single shot whose clip
    exists is given its old opening unless `opening` is off."""
    from lumos_api import lumos
    shots = g["shots"]
    solo = len(shots) == 1
    seconds, _ = group_timing(shots)
    if not GEN_MIN_SECONDS <= seconds <= GEN_MAX_SECONDS:
        raise ValueError(f"{g['id']}: {seconds}s is outside the {GEN_MIN_SECONDS}–{GEN_MAX_SECONDS}s generation range")
    # A forced take that replaces a clip is a quality reshoot of the shot or of the group, whichever is shot.
    reworked = force and any(p.path("clips", f"{x['id']}.mp4").exists() for x in shots)
    counter, limit = f"reshoot:{g['id']}", SHOT_RESHOOTS if solo else GROUP_RESHOOTS
    planned = reference_images(p, s, shots, solo and opening)
    waiting = [f"{e['id']}（{why}）" for e in stills.for_shots(s, shots)
               for ready, why in [stills.status(p, s, e)] if not ready]
    if waiting:
        raise ValueError(f"{g['id']}: 参考图还不能用，未提交：{'；'.join(waiting)}。先 stills {p.name} 生成，看过对照图和原图，"
                         f"能用就 stills {p.name} --ok <id>")
    folder = p.path("clips") if solo else p.path("clips", "groups")
    picked = {}
    for i in planned:
        if i["kind"] == "still":
            # The take keeps its own copy (a redraw replaces stills/<id>.png). It is named by its content, so a
            # reshoot that never lands leaves the copy the existing clip was shot from in place.
            picked[i["still"]] = digest = _content(i["path"])
            i["path"] = stills.snapshot(i["path"], folder / f"{g['id']}.still-{i['still']}.{digest[:8]}.jpg")
    images = materialize(p, planned)
    if not images and (fallback := look_fallback(p, s, shots, planned)):
        _log(f"{p.name} {g['id']}: 要接的画面都不能用，改带 {fallback[0]['shot']} 的结尾只作画风参考")
        planned += fallback
        images = materialize(p, fallback)
    if not images:
        lost = [f"{i['shot']} 的接力帧（{_relay_why(p, i['shot'], i['which'])}）" if i["kind"] == "relay" else
                f"{i['shot']} 上一版的开头（没有能用的干净画面）" for i in planned if i["kind"] in ("relay", "opening")]
        raise ValueError(f"{g['id']}: no reference image -- " + (
            f"要接的画面都不能用：{'；'.join(lost)}。重拍这些镜头，或给这个地点画站位图、给出镜的人定妆照" if lost else
            "give its location a place or a stage, or cast someone with a sheet"))
    if len(images) > MAX_IMAGES:
        raise ValueError(f"{g['id']}: {len(images)} reference images, Magi-2 takes at most {MAX_IMAGES} -- split it")
    refs = [i["path"] for i in images]
    prompt = take_prompt(p, s, shots, images)
    if len(prompt) > MAX_PROMPT:
        raise ValueError(f"{g['id']}: the prompt has {len(prompt)} characters, Magi-2 takes {MAX_PROMPT}")
    dst = folder / f"{g['id']}.mp4"
    write(dst.with_suffix(".prompt.txt"), prompt)
    aspect = p.brief["aspect"]

    def submit():
        if reworked and p.state().get(counter, 0) >= limit:
            raise ValueError(f"{g['id']} 已{'单镜' if solo else '整组'}返工 {limit} 次，达到上限，未提交。"
                             + (f"用 pick {p.name} {g['id']} 列出各版，选最好的一版。" if solo else
                                f"满 {GEN_MIN_SECONDS} 秒的镜头用 --solo 单拍，其余用 pick {p.name} <镜号> 逐镜选最好的一版。"))
        uploaded = [_upload(r, "image-to-video") for r in refs]
        return lumos.submit_image_to_video(prompt, uploaded, duration=seconds, aspect_ratio=aspect)

    fp = _fingerprint(prompt, seconds, MODEL, RESOLUTION, "reference", aspect, *(_content(r) for r in refs))
    relay = {i["shot"]: i["source"] for i in images if i["kind"] == "relay"}     # the clips the frames came from
    _wait_download(p, f"clip:{g['id']}", submit, dst, fingerprint=fp, reroll=force, poll=poll,
                   landed=media.drop_repeats, replacing=(lambda: takes.keep(p, shots[0]["id"])) if solo else None)
    if solo:
        result = dst
        dst.with_suffix(".src.json").unlink(missing_ok=True)
        _discard_review(dst)
    else:
        result = split_group(p, g, dst)
    # What the shot clips were shot from, written once they are the new take's (a failed split keeps the old ones).
    write(dst.with_suffix(".refs.json"), {"images": [str(r) for r in refs], "relay": relay, "stills": picked})
    for old in folder.glob(f"{g['id']}.still-*.jpg"):             # copies the take is no longer shot from
        if old.name not in {Path(r).name for r in refs}:
            old.unlink(missing_ok=True)
    if reworked:
        p.remember(counter, p.state().get(counter, 0) + 1)
    return result


# ---------------------------------------------------------------- local review material

def qa_one(p: Project, shot: dict, force: bool = False) -> dict:
    result = dialogue.prepare(p, shot, force=force)
    try:
        picture = look.status(look.prepare(p, shot, force=force))
    except Exception as error:          # picture hints are an aid; `look` reports the failure again
        picture = f"画面提示失败：{error}"
    _log(f"{p.name} {shot['id']} {dialogue.status(result)} {picture}  {result['sheet']}  {result['audio'] or ''}")
    return result


def qa(p: Project, only: list[str] | None = None, force: bool = False, workers: int = 6) -> dict:
    """Prepare existing clips for listening and looking without submitting any new work."""
    jobs = {}
    for shot in p.script()["shots"]:
        sid = shot["id"]
        if (only and sid not in only) or (not only and not p.path("clips", f"{sid}.mp4").exists()):
            continue
        jobs[sid] = lambda shot=shot: qa_one(p, shot, force)
    return _parallel(jobs, workers)
