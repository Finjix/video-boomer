"""Generation stages: location plates and keyframes (GPT-Image-2.6), the cover, Magi-2 clips, and clip QA (Gemini).

Every submission's generation id is written to state.json before waiting, so a rerun resumes the wait instead of
paying for a new generation. Work runs in parallel threads; existing outputs are skipped unless forced.
"""
from __future__ import annotations

import concurrent.futures as cf
import json
import time
import traceback
from pathlib import Path

from boomer import gemini, lumos, net
from boomer.drama import media
from boomer.drama.project import Project, read, write

IMAGE_MODEL = "gpt-image-2.6-flare"
NO_TEXT = "No subtitles, no captions, no watermark, no logo, no extra text anywhere except text explicitly requested above."


def _log(msg: str) -> None:
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def _image_aspect(p: Project) -> str:
    return p.brief["aspect"]


def _fingerprint(*parts) -> str:
    import hashlib
    return hashlib.sha1("\n".join(str(x) for x in parts).encode("utf-8")).hexdigest()[:16]


def _wait_download(p: Project, key: str, submit, dst: Path, suffix: str, timeout: float = 3600, retries: int = 1,
                   fingerprint: str | None = None) -> Path:
    """Submit once (or reuse the stored id), wait, download to dst; a failed generation is resubmitted `retries` times.
    A stored id is reused only for the same `fingerprint` (prompt + references), so an edited shot is never
    answered with its old generation."""
    stored = p.state().get(key) or {}
    if fingerprint and stored.get("generation_id") and stored.get("fingerprint") != fingerprint:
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


def _parallel(jobs: dict, workers: int) -> dict:
    """Run {name: thunk} concurrently; returns {name: result or Exception}."""
    results = {}
    with cf.ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(fn): name for name, fn in jobs.items()}
        for f in cf.as_completed(futures):
            name = futures[f]
            try:
                results[name] = f.result()
            except Exception as error:   # report every failure, keep the others going
                results[name] = error
                _log(f"{name}: FAILED {error}")
                traceback.print_exc()
    return results


_UPLOADS: dict = {}


def _light(path: Path, limit: int = 3_000_000) -> Path:
    """Large reference images go up as high-quality JPEG (the service times out fetching big PNGs)."""
    path = Path(path)
    if path.suffix.lower() not in (".png", ".webp") or path.stat().st_size <= limit:
        return path
    from PIL import Image
    out = path.with_name(path.stem + ".ref.jpg")
    if not out.exists() or out.stat().st_mtime < path.stat().st_mtime:
        with Image.open(path) as im:
            im.convert("RGB").save(out, "JPEG", quality=92)
    return out


def _upload(path: Path, kind: str) -> dict:
    path = _light(path)
    key = (str(path), kind)
    if key not in _UPLOADS:
        _UPLOADS[key] = lumos.upload(path, kind)
    return dict(_UPLOADS[key])


# ---------------------------------------------------------------- images

def _cast_map(p: Project, script: dict) -> dict:
    return {c["id"]: {**c, "path": p.asset_path(c["asset"])} for c in script.get("cast", [])}


def plates(p: Project, only: list[str] | None = None, force: bool = False, workers: int = 6) -> dict:
    s = p.script()
    jobs = {}
    for loc in s.get("locations", []):
        if only and loc["id"] not in only:
            continue
        dst = p.path("plates", f"{loc['id']}.png")
        if dst.exists() and not force:
            continue
        prompt = f"{s.get('style', '')}\nEstablishing environment plate for a live-action film: {loc['plate_prompt']}\n{NO_TEXT}"
        if force:
            p.remember(f"plate:{loc['id']}", None)
        jobs[loc["id"]] = (lambda prompt=prompt, dst=dst, lid=loc["id"]: _wait_download(
            p, f"plate:{lid}", lambda: lumos.submit_image(prompt, model=IMAGE_MODEL, aspect_ratio=_image_aspect(p),
                                                         resolution="2K", quality="high"), dst, ".png", 1800))
    dst_dir = p.path("plates"); dst_dir.mkdir(parents=True, exist_ok=True)
    return _parallel(jobs, workers)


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
    prompt = "\n".join([s.get("style", ""), "Reference images:", *legend, *staging,
                        f"Shot ({shot.get('shot', '')}): {shot['keyframe_prompt']}",
                        "This is the first frame of a live-action film shot, photorealistic, natural skin texture, "
                        "cinematic lighting, real people (not 3D, not cartoon)."
                        + (" Every character is caught mid-expression and mid-gesture (brows, eyes, mouth and hands "
                           "already acting), never a neutral or posed face." if shot.get("cast") else ""),
                        SNOW_STILL, NO_TEXT])
    return prompt, refs


# A keyframe with motion-blurred snow streaks painted over the sky gets animated as a frozen backdrop: Magi keeps
# the streaks where they are. Only a few sharp flakes go into the still; the video prompt makes the snow fall.
SNOW_STILL = ("Falling snow, if any, appears only as a few small sharp separate flakes in mid-air; do NOT paint "
              "motion-blurred snow streaks, a snowfall texture or a hazy snow overlay across the background or sky "
              "(the snowfall is animated later). Snow lying on the ground and on clothes is fine.")
SNOW_MOVING = ("背景要像真实外景一样是活的：远处的风雪雾气被风吹着缓缓翻滚流动，地面积雪被风吹起贴地飘移，天上的云在移动，"
               "空中有适量细雪随风斜着飘落（自然、不要铺满画面），人物的头发、毛领和衣角被风吹动；"
               "背景绝不能像一张静止的照片或贴图；")
EXTRAS_MOVING = ("画面里的群演、路人和窗内的人也全程在动（吃饭、说笑、举杯、转头、走动），不能像照片一样定格不动；")


def keyframes(p: Project, only: list[str] | None = None, force: bool = False, workers: int = 8) -> dict:
    s = p.script()
    jobs = {}
    p.path("keyframes").mkdir(parents=True, exist_ok=True)
    for shot in s["shots"]:
        sid = shot["id"]
        if only and sid not in only:
            continue
        dst = p.path("keyframes", f"{sid}.png")
        if dst.exists() and not force:
            continue
        if force:
            p.remember(f"keyframe:{sid}", None)
        prompt, refs = keyframe_prompt(p, s, shot)
        write(p.path("keyframes", f"{sid}.prompt.txt"), prompt)

        def job(prompt=prompt, refs=refs, dst=dst, sid=sid):
            def submit():
                uploads = [_upload(r, "image-to-image") for r in refs]
                if uploads:
                    return lumos.submit_image(prompt, uploads, model=IMAGE_MODEL, aspect_ratio=_image_aspect(p),
                                              resolution="2K", quality="high")
                return lumos.submit_image(prompt, model=IMAGE_MODEL, aspect_ratio=_image_aspect(p), resolution="2K",
                                          quality="high")
            return _wait_download(p, f"keyframe:{sid}", submit, dst, ".png", 1800,
                                  fingerprint=_fingerprint(prompt, *refs))
        jobs[sid] = job
    return _parallel(jobs, workers)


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

    def submit():
        return lumos.submit_image(prompt, [_upload(r, "image-to-image") for r in refs], model=IMAGE_MODEL,
                                  aspect_ratio=_image_aspect(p), resolution="2K", quality="high")
    return _wait_download(p, "cover", submit, dst, ".png", 1800, fingerprint=_fingerprint(prompt, *refs))


# ---------------------------------------------------------------- clips

def gen_seconds(shot: dict) -> int:
    """Magi spreads the lines over the whole generation, so it gets the least time the lines need at a brisk pace
    (4 s is its minimum): <=16 chars 4 s, <=24 chars 5 s, more 6 s."""
    chars = sum(len(d.get("line", "")) for d in shot.get("dialogue", []))
    need = 4 if chars <= 16 else 5 if chars <= 24 else 6
    if shot.get("gen_seconds"):
        # +2 s at most: +1 for action, +1 more when Magi still cuts the last word at the clip end
        return max(4, min(need + 2 if chars else 12, int(shot["gen_seconds"])))
    return need


def video_prompt(p: Project, s: dict, shot: dict) -> str:
    talk = bool(shot.get("dialogue"))
    pace = ("台词用中文普通话说出，口型同步；像网剧短剧吵架一样语速快、节奏紧：镜头一开始就立刻开口，"
            "一句接一句不停顿，说完马上接动作反应；" if talk else "")
    if len({d.get("who") for d in shot.get("dialogue", [])}) > 1:
        pace += "画面里的人按台词顺序轮流说话，说话的人嘴动，其他人不说话只做反应；"
    move = (f"镜头：{shot.get('shot', '')}，运镜只做这一个：{shot['camera']}，从首帧构图开始，不切换景别、不新增人物；"
            if shot.get("camera") else "")
    people = bool(shot.get("cast"))
    acting = (f"表演节拍：{shot['acting']}\n" if shot.get("acting") else "")
    if shot.get("end_state"):
        acting += f"末态：这一镜结束时{shot['end_state']}；动作做完整，不提前停住。\n"
    perform = ("表演像短剧喜剧演员：表情随台词实时变化、有起有落，眉毛、眼神、嘴角、头部和肩膀一直有细节动作，"
               "说话时带手势；不要面无表情地念台词，不要僵住不动，不要一个表情从头摆到尾；不说话的人也要有明显的表情反应；"
               if people else "")
    snowy = "雪" in shot.get("video_prompt", "") + shot.get("keyframe_prompt", "") or "snow" in shot.get("keyframe_prompt", "")
    tail = ("写实真人电影质感，真人演员表演，表情生动夸张但真实；保持人物外观、服装与场景一致；" + perform + move
            + (SNOW_MOVING if snowy else "") + EXTRAS_MOVING + pace + "保留环境音（风雪声等）；画面中不要出现字幕或任何新增文字。")
    if shot.get("mode") == "reference":
        cast = _cast_map(p, s)
        legend = "；".join(f"参考图{i + 1}是{cast[w]['look_zh']}（{cast[w]['name']}）" for i, w in enumerate(shot.get("cast", [])))
        return f"{legend}。\n{shot['video_prompt']}\n{acting}{tail}"
    return f"{shot['video_prompt']}\n{acting}{tail}"


def clips(p: Project, only: list[str] | None = None, force: bool = False, workers: int = 8) -> dict:
    s = p.script()
    aspect = p.brief["aspect"]
    p.path("clips").mkdir(parents=True, exist_ok=True)
    jobs = {}
    for shot in s["shots"]:
        sid = shot["id"]
        if only and sid not in only:
            continue
        dst = p.path("clips", f"{sid}.mp4")
        if dst.exists() and not force:
            continue
        if force:
            p.remember(f"clip:{sid}", None)
        prompt = video_prompt(p, s, shot)
        write(p.path("clips", f"{sid}.prompt.txt"), prompt)
        seconds = gen_seconds(shot)
        if shot.get("mode") == "reference":
            cast = _cast_map(p, s)
            refs = [cast[w]["path"] for w in shot.get("cast", [])]
            kf = p.path("keyframes", f"{sid}.png")
            if kf.exists():
                refs.append(kf)

            def submit(refs=refs, prompt=prompt, seconds=seconds):
                return lumos.submit_image_to_video(prompt, [_upload(r, "image-to-video") for r in refs],
                                                   duration=seconds, aspect_ratio=aspect)
        else:
            kf = p.path("keyframes", f"{sid}.png")
            if not kf.exists():
                raise FileNotFoundError(f"{sid}: keyframe missing, run keyframes first")

            def submit(kf=kf, prompt=prompt, seconds=seconds):
                return lumos.submit_frames_to_video(_upload(kf, "image-to-video"), None, prompt, duration=seconds,
                                                    aspect_ratio=aspect)
        fp = _fingerprint(prompt, seconds, shot.get("mode"), p.path("keyframes", f"{sid}.png").stat().st_mtime
                          if p.path("keyframes", f"{sid}.png").exists() else "")
        jobs[sid] = (lambda submit=submit, dst=dst, sid=sid, fp=fp: _wait_download(p, f"clip:{sid}", submit, dst, ".mp4",
                                                                                   3600, fingerprint=fp))
    return _parallel(jobs, workers)


# ---------------------------------------------------------------- QA

QA_PROMPT = """你是 AI 视频质检。这是一个买量短剧镜头的生成结果（附音频）。
镜头意图：{intent}
预期台词：{lines}
请：1) 逐字转写实际说出的中文台词，给出每句开始/结束秒数（精确到0.05秒）和说话人外观；若与预期台词读音一致，用预期台词的写法（避免同音错字）；
2) 检查问题：人物外观是否与首帧一致、口型是否对上、有无肢体/手/脸崩坏、动作是否符合意图、是否有明显 AI 感；
   台词是否完整说完（结尾被截断要指出）。只有当你确实在画面中看到额外生成的字幕/乱码文字时才报告文字问题，
   画面设计中本来就有的灯牌、屏幕、面板文字不算问题；不确定就不要报。
3) best_in/best_out：能剪进成片的最紧凑区间，必须包含该镜头的关键动作（如砸、掀、转身、指向）和完整台词，
   去掉开头静止帧、结尾多余停顿与崩坏段。
只输出 JSON：{{"lines":[{{"text":"","start":0,"end":0,"speaker":""}}],"matches_script":true,
"issues":["问题"],"severity":0-3（0无问题，3必须重做）,"best_in":秒,"best_out":秒,"verdict":"ok|regen","regen_hint":"若需重做，如何改提示词"}}"""


def qa(p: Project, only: list[str] | None = None, force: bool = False, workers: int = 6) -> dict:
    s = p.script()
    jobs = {}
    for shot in s["shots"]:
        sid = shot["id"]
        clip = p.path("clips", f"{sid}.mp4")
        out = p.path("clips", f"{sid}.qa.json")
        if (only and sid not in only) or not clip.exists() or (out.exists() and not force):
            continue

        def job(shot=shot, sid=sid, clip=clip, out=out):
            proxy = media.proxy(clip, p.path("clips", f"{sid}.proxy.mp4"), height=480, fps=12)
            media.sheet(clip, p.path("clips", f"{sid}.sheet.jpg"), fps=2, columns=6, width=320)
            lines = "；".join(f"“{d['line']}”" for d in shot.get("dialogue", [])) or "（无台词）"
            result = gemini.generate([QA_PROMPT.format(intent=shot.get("video_prompt", ""), lines=lines), proxy],
                                     json_out=True, thinking="high")
            result["lines"] = media.snap_lines(media.energy(clip), [
                {**l, "rough": [float(l["start"]), float(l["end"])]} for l in result.get("lines", [])])
            result["clip_seconds"] = media.duration(clip)
            write(out, result)
            _log(f"{sid}: QA severity {result.get('severity')} {result.get('verdict')} {result.get('issues')}")
            return result
        jobs[sid] = job
    return _parallel(jobs, workers)
