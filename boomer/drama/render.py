"""Generate stills and video, split groups and prepare local review material.

Every Seedance 2.6 submission's generation id is written to state.json before waiting, so a rerun resumes the wait instead
of paying for a new generation (also a rerun of a `--force` command: force only replaces a generation that already
finished). A failed request is retried 4 times, 3 minutes apart (LUMOS_RETRIES), resubmitting only after the
generation itself failed; then the clip is skipped and reported. A shot is reshot for quality at most
QUALITY_RESHOOTS times (forced takes that replace its clip). Work runs in parallel threads and streams: a
keyframe starts as soon as its plate and master exist, and a clip's QA as soon as its group is split. Existing outputs are skipped unless forced.
"""
from __future__ import annotations

import concurrent.futures as cf
import hashlib
import json
import math
import threading
import time
import traceback
from pathlib import Path

from boomer import codex_image
from boomer.drama import creative, dialogue, media
from boomer.drama.project import Project, cache_dir, read, write

NO_TEXT = "No subtitles, no captions, no watermark, no logo, no extra text anywhere except text explicitly requested above."
SCALE = ("Keep people and props in realistic, coherent proportion, as in a real photo, with no size exaggeration for "
         "effect, and keep the scale the same across this scene. Anything a person sits in must be big enough for their "
         "whole body, with knees, legs or hands on the rim visible so they clearly sit inside it. Show convincing poses, "
         "contact and occlusion. Avoid busts, floating heads, truncated bodies or people dwarfed by props.")
# 9:16: subtitles sit at y~1530-1610 and the warning banner at y~1818-1894 of 1920, so faces and key props stay in the
# middle band (vertical films are also framed this way in their prompts; see the skill's 竖版 notes)
VERTICAL_SAFE = ("Vertical 9:16 frame: all faces sit in the middle band of the frame; keep the top 15% and the bottom "
                 "quarter free of faces and key props (subtitles and a banner go there).")
LUMOS_RETRIES = 4          # retries after a failed Lumos request, then the clip is skipped and reported
LUMOS_RETRY_DELAY = 180    # seconds between them
LUMOS_POLL = 60            # seconds between status checks of a submitted generation
LUMOS_TIMEOUT_RETRIES = 4  # independent of other failures
QUALITY_RESHOOTS = 4       # forced reshoots of a shot that already has a clip, counted in state.json as reshoot:<shot>


def _log(msg: str) -> None:
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def _fingerprint(*parts) -> str:
    return hashlib.sha1("\n".join(str(x) for x in parts).encode("utf-8")).hexdigest()[:16]


def _content(path: Path) -> str:
    """A file's content hash: a redrawn keyframe changes the fingerprint, a touched or re-extracted identical one not."""
    return hashlib.sha1(Path(path).read_bytes()).hexdigest()[:16]


def _wait_download(p: Project, key: str, submit, dst: Path, *, fingerprint: str, reroll: bool = False) -> Path:
    """Keep confirmed timeouts separate from other errors. Only terminal failures clear a saved ID."""
    from lumos_api import lumos
    errors = []
    failures = 0
    while True:
        try:
            return _wait_download_once(p, key, submit, dst, fingerprint=fingerprint, reroll=reroll and not errors)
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


def _wait_download_once(p: Project, key: str, submit, dst: Path, *, fingerprint: str, reroll: bool = False) -> Path:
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
        done = lumos.wait(gid, timeout=None, poll=LUMOS_POLL)
    except lumos.GenerationFailed as error:
        if error.generation.get("generation_id") != gid:
            raise ValueError(f"{key}: mismatched generation ID for {gid}") from error
        timeouts = state.get("timeouts", 0) + int(error.timed_out)
        p.remember(key, {"fingerprint": fingerprint, "timeouts": timeouts} if timeouts else None)
        raise
    tmp = dst.with_suffix(".download.mp4")
    net.download(lumos.result_urls(done)[0], tmp, timeout=600)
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
    """Seedance 2.6 takes reference images with edges of 300-6000 px and an aspect ratio within 2:5-5:2."""
    from lumos_api import lumos
    from PIL import Image
    with Image.open(path) as im:
        w, h = im.size
    (low, high), (narrow, wide) = lumos.SEEDANCE_LIMITS["image_edge"], lumos.SEEDANCE_LIMITS["image_aspect"]
    if not (low <= min(w, h) and max(w, h) <= high and narrow <= w / h <= wide):
        raise ValueError(f"{path}: {w}x{h} -- Seedance 2.6 reference images need edges of {low}-{high} px and an "
                         f"aspect ratio within 2:5-5:2; redraw or pad it")


def _upload(path: Path, kind: str) -> dict:
    """Upload once per file version and kind (a redrawn keyframe at the same path goes up again)."""
    from lumos_api import lumos
    check_image(path)
    path = _light(path)
    stat = path.stat()
    key = (str(path), stat.st_size, stat.st_mtime_ns, kind)
    with _asset_lock(("upload", key)):
        if key not in _UPLOADS:
            _UPLOADS[key] = lumos.upload(path, kind)
        return dict(_UPLOADS[key])


# ---------------------------------------------------------------- images

def _draw(p: Project, key: str, prompt: str, refs: list[Path], dst: Path) -> Path:
    """One Codex image_gen call: the prompt with the reference images attached in order, saved to dst."""
    threads = []
    codex_image.generate(prompt, dst, [_light(r) for r in refs], aspect=p.brief["aspect"], on_thread=threads.append)
    p.remember(key, {"codex_thread": threads[-1] if threads else None, "done": True,
                     "fingerprint": _fingerprint(prompt, *refs)})
    _log(f"{p.name} {key}: saved {dst.name} (codex {threads[-1] if threads else '?'})")
    return dst


def _cast_map(p: Project, script: dict) -> dict:
    return {c["id"]: {"name": c["id"], "look_zh": c.get("name", c["id"]), **c, "path": p.asset_path(c["asset"])}
            for c in script.get("cast", [])}


def plate_prompt(s: dict, loc: dict) -> str:
    return f"{s.get('style', '')}\nEstablishing environment plate for a live-action film: {loc['plate_prompt']}\n{NO_TEXT}"


def plates(p: Project, only: list[str] | None = None, force: bool = False, workers: int = 6) -> dict:
    s = p.script()
    jobs = {}
    for loc in s.get("locations", []):
        if not loc.get("plate_prompt") or (only and loc["id"] not in only):
            continue
        dst = p.path("plates", f"{loc['id']}.png")
        if dst.exists() and not force:
            continue
        jobs[loc["id"]] = lambda loc=loc, dst=dst: _draw(p, f"plate:{loc['id']}", plate_prompt(s, loc), [], dst)
    p.path("plates").mkdir(parents=True, exist_ok=True)
    return _parallel(jobs, workers)


def _ensure_plate(p: Project, s: dict, location: str | None) -> None:
    """Draw a missing location plate once, however many keyframe jobs of that location ask for it at the same time."""
    loc = next((l for l in s.get("locations", []) if l.get("id") == location), None)
    dst = p.path("plates", f"{location}.png")
    if not loc or not loc.get("plate_prompt") or dst.exists():
        return
    with _asset_lock(dst):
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


def _fit_refs(entries: list[tuple[str, Path, str, str]]) -> tuple[list[Path], list[str]]:
    """Number (kind, path, legend, look) references as Image 1..N within Codex's cap. Over the cap the plate goes
    first (the staging master or the place text covers it), then the last character sheets, whose people keep their
    look in words."""
    limit = codex_image.MAX_REFS
    if len(entries) > limit:
        entries = [e for e in entries if e[0] != "plate"]
    dropped = []
    while len(entries) > limit:
        last = max(i for i, e in enumerate(entries) if e[0] == "cast")
        dropped.append(entries.pop(last)[3])
    legend = [f"Image {n} = {text}" for n, (_, _, text, _) in enumerate(entries, 1)]
    legend += [f"No reference image attached for {look}" for look in reversed(dropped)]
    return [path for _, path, _, _ in entries], legend


def master_prompt(p: Project, s: dict, loc: dict) -> tuple[str, list[Path]]:
    cast = _cast_map(p, s)
    entries = []
    for who in location_cast(s, loc["id"]):
        c = cast[who]
        entries.append(("cast", c["path"], f"{c['name']} (character sheet; use this exact face, hair, body shape and "
                        f"costume; do NOT copy hand-held props from the sheet): {c.get('look_en', '')}",
                        f"{c['name']}: {c.get('look_en', '')}"))
    plate = p.path("plates", f"{loc['id']}.png")
    if plate.exists():
        entries.append(("plate", plate, "the location plate; this exact place, layout, lighting and colour palette.", ""))
    refs, legend = _fit_refs(entries)
    names = "、".join(cast[w]["name"] for w in location_cast(s, loc["id"]))
    prompt = "\n".join([
        s.get("style", ""), "Reference images:", *legend,
        f"Staging master of this location: one wide shot from the main camera position showing the whole space and "
        f"every character ({names}) in their fixed places. Make each pose clear even when props partly conceal "
        f"the actors. Every later shot of this location copies where each person stands, which way "
        f"they face, their relative heights, and where the doors, windows and key props are.",
        f"Place: {loc.get('plate_prompt', '')}",
        *([f"Staging (keep exactly; left/right as seen from this main camera): {loc['blocking']}"]
          if loc.get("blocking") else []),
        *([f"Background: {loc['background_motion']}"] if loc.get("background_motion") else []),
        "Photorealistic live-action film still, natural skin texture, cinematic lighting, real people (not 3D, "
        "not cartoon).", SCALE, NO_TEXT])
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
    with _asset_lock(dst):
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
    for loc in s.get("locations", []):
        if only and loc["id"] not in only:
            continue
        stages = [x for x in s.get("shots", []) if x.get("location") == loc["id"] and wants_stage(s, x)]
        if stages and (force or any(not stage_path(p, x).exists() for x in stages)):
            base = jobs.pop(loc["id"], None)
            jobs[loc["id"]] = lambda base=base, stages=stages: [base and base()] + [
                draw_stage(p, s, x) if force or not stage_path(p, x).exists() else stage_path(p, x) for x in stages]
    return _parallel(jobs, workers)


# A shot's `changes` is a lasting change to its location (a wall pushed over, furniture moved, someone moved to
# another place, a prop broken or taken away): it is complete when the shot ends and holds for every later shot of
# the location. Each change gets a stage master, masters/<location>@<shot>.png, drawn from the stage before it (the
# staging master for the first) with just that change applied. Later keyframes and takes of the location get the
# stage master of the moment they are in, so a cut back to the wide shot shows the changed room instead of the
# opening layout the plate and staging master still show.

def stage_shot(s: dict, shot: dict) -> dict | None:
    """The last earlier shot of the same location with `changes`: the stage this shot is in (None = the opening)."""
    last = None
    for x in s.get("shots", []):
        if x.get("id") == shot.get("id"):
            return last
        if x.get("location") == shot.get("location") and x.get("changes"):
            last = x
    return last


def stage_changes(s: dict, shot: dict) -> list[tuple[str, str]]:
    """(shot id, change) of every lasting change of the location before this shot, in order."""
    out = []
    for x in s.get("shots", []):
        if x.get("id") == shot.get("id"):
            break
        if x.get("location") == shot.get("location") and x.get("changes"):
            out.append((x["id"], x["changes"]))
    return out


def wants_stage(s: dict, shot: dict) -> bool:
    """A change gets a stage master when its location has a staging master and a later shot there has people."""
    if not shot.get("changes") or not wants_master(s, shot.get("location")):
        return False
    shots = s.get("shots", [])
    i = next(k for k, x in enumerate(shots) if x.get("id") == shot.get("id"))
    return any(x.get("location") == shot.get("location") and x.get("cast") for x in shots[i + 1:])


def stage_path(p: Project, shot: dict | None, location: str | None = None) -> Path:
    """The stage master after `shot`'s change, or the location's staging master when shot is None."""
    if shot is None:
        return p.path("masters", f"{location}.png")
    return p.path("masters", f"{shot['location']}@{shot['id']}.png")


def current_master(p: Project, s: dict, shot: dict) -> Path:
    """The master the shot is staged from: the stage master of the last change before it, else the staging master."""
    stage = stage_shot(s, shot)
    path = stage_path(p, stage, shot.get("location"))
    return path if stage is None or path.exists() else stage_path(p, None, shot.get("location"))


def stage_files(s: dict) -> list[str]:
    return [f"masters/{x['location']}@{x['id']}.png" for x in s.get("shots", []) if wants_stage(s, x)]


def stage_prompt(p: Project, s: dict, shot: dict) -> tuple[str, list[Path]]:
    cast = _cast_map(p, s)
    before = stage_path(p, stage_shot(s, shot), shot["location"])
    entries = [("master", before, "the staging master of this location just before this change (wide view from "
                "the main camera): copy its camera, framing, room, lighting, people, poses and props exactly, "
                "except for the change below.", "")]
    for who in location_cast(s, shot["location"]):
        c = cast[who]
        entries.append(("cast", c["path"], f"{c['name']} (character sheet; same face, hair, body and costume; no "
                        f"hand-held props from the sheet): {c.get('look_en', '')}", f"{c['name']}: {c.get('look_en', '')}"))
    refs, legend = _fit_refs(entries)
    loc = next((l for l in s.get("locations", []) if l.get("id") == shot["location"]), {})
    prompt = "\n".join([
        s.get("style", ""), "Reference images:", *legend,
        f"Stage master of this location after shot {shot['id']}: the same wide frame as Image 1 with exactly this "
        f"lasting change applied, fully completed: {shot['changes']}",
        "Everything the change does not name stays exactly as in Image 1: walls, furniture and props in the same "
        "places, every person in the same place, facing and pose. Every later shot of this location copies this "
        "state, so make the change clearly visible.",
        *([f"Place: {loc['plate_prompt']}"] if loc.get("plate_prompt") else []),
        "Photorealistic live-action film still, natural skin texture, cinematic lighting, real people (not 3D, "
        "not cartoon).", SCALE, NO_TEXT])
    return prompt, refs


def draw_stage(p: Project, s: dict, shot: dict) -> Path:
    """One change's stage master; the masters it builds on are drawn first when missing."""
    _ensure_stage(p, s, shot)
    prompt, refs = stage_prompt(p, s, shot)
    dst = stage_path(p, shot)
    dst.parent.mkdir(parents=True, exist_ok=True)
    write(dst.with_suffix(".prompt.txt"), prompt)
    return _draw(p, f"stage:{shot['location']}@{shot['id']}", prompt, refs, dst)


def _ensure_stage(p: Project, s: dict, shot: dict) -> None:
    """Draw the staging master and the stage masters up to the stage this shot is in, each once."""
    location = shot.get("location")
    _ensure_master(p, s, location)
    if not p.path("masters", f"{location}.png").exists():
        return
    for sid, _ in stage_changes(s, shot):
        x = next(x for x in s["shots"] if x["id"] == sid)
        dst = stage_path(p, x)
        if not wants_stage(s, x) or dst.exists():
            continue
        with _asset_lock(dst):
            if not dst.exists():
                prompt, refs = stage_prompt(p, s, x)
                write(dst.with_suffix(".prompt.txt"), prompt)
                _draw(p, f"stage:{location}@{sid}", prompt, refs, dst)


def draw_keyframe(p: Project, s: dict, shot: dict) -> Path:
    """A shot's keyframe; its location plate and staging master (references) are drawn first when missing."""
    if not shot.get("keyframe_prompt"):
        raise ValueError(f"{shot['id']}: add a keyframe_prompt or supply a keyframe image")
    _ensure_plate(p, s, shot.get("location"))
    if shot.get("cast"):
        _ensure_stage(p, s, shot)
    prompt, refs = keyframe_prompt(p, s, shot)
    write(p.path("keyframes", f"{shot['id']}.prompt.txt"), prompt)
    return _draw(p, f"keyframe:{shot['id']}", prompt, refs, p.path("keyframes", f"{shot['id']}.png"))


def keyframe_prompt(p: Project, s: dict, shot: dict) -> tuple[str, list[Path]]:
    cast = _cast_map(p, s)
    entries = []
    master = current_master(p, s, shot)
    changed = stage_changes(s, shot)
    has_master = bool(shot.get("cast")) and master.exists()
    for who in shot.get("cast", []):
        c = cast[who]
        entries.append(("cast", c["path"], f"{c['name']} (character sheet; use this exact face, hair, body shape and "
                        f"costume; do NOT copy hand-held props from the sheet such as canes, ropes or bags unless the "
                        f"shot asks for them): {c.get('look_en', '')}",
                        f"{c['name']}" + (" (keep them as in the staging master)" if has_master else "")
                        + f": {c.get('look_en', '')}"))
    plate = p.path("plates", f"{shot.get('location')}.png")
    if plate.exists():
        entries.append(("plate", plate, "the location plate; keep this environment, lighting and colour palette.", ""))
    if has_master:
        entries.append(("master", master, ("the stage master of this location as it is now, after the lasting "
                        "changes listed below" if "@" in master.name else "the staging master of this location")
                        + " (wide view from the main camera): keep exactly where each person stands, which way they face, their relative heights, and "
                        "where the doors, windows and key props are; it also shows the environment, lighting and "
                        "colour palette to keep; this shot only moves the camera (its own angle, size and framing "
                        "below), the poses, expressions and things in hand come from the shot description, and only "
                        "the people this shot describes appear in it.", ""))
    refs, legend = _fit_refs(entries)
    staging = []
    loc = next((l for l in s.get("locations", []) if l.get("id") == shot.get("location")), {})
    if loc.get("blocking") and shot.get("cast") and changed:
        staging.append(f"Opening staging of this location (left/right as seen from the main camera): {loc['blocking']}")
    elif loc.get("blocking") and shot.get("cast"):
        staging.append(f"Fixed staging for this location, identical in every shot here (keep left/right sides, facing "
                       f"and relative heights; a reverse angle moves the camera, not the people): {loc['blocking']}")
    if changed:
        staging.append("Lasting changes that already happened here; they hold in this shot and never revert: "
                       + " ".join(f"({n}) after {sid}: {text}" for n, (sid, text) in enumerate(changed, 1)))
    shots = s.get("shots", [])
    i = next((k for k, x in enumerate(shots) if x.get("id") == shot.get("id")), 0)
    if i and shots[i - 1].get("end_state") and shots[i - 1].get("location") == shot.get("location"):
        staging.append(f"Continuity: the previous shot ended like this, so props in hand, clothes and anything that "
                       f"already happened carry over: {shots[i - 1]['end_state']}")
    behind = shot.get("background") or loc.get("background_motion")
    if behind:
        staging.append(f"Background of this shot (always this same location as in the references, never plain sky or some other place): {behind}")
    vertical = p.brief["aspect"] == "9:16" and "middle band" not in shot["keyframe_prompt"]
    prompt = "\n".join([s.get("style", ""), "Reference images:", *legend, *staging,
                        f"Shot ({shot.get('shot', '')}): {shot['keyframe_prompt']}",
                        "This is the first frame of a live-action film shot, photorealistic, natural skin texture, "
                        "cinematic lighting, real people (not 3D, not cartoon)."
                        + (" Every character is caught mid-expression and mid-gesture (brows, eyes, mouth and hands "
                           "already acting), never a neutral or posed face." if shot.get("cast") else ""),
                        *([VERTICAL_SAFE] if vertical else []), SCALE, NO_TEXT])
    return prompt, refs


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
    for name in stage_files(s):
        if not p.path(name).exists():
            x = next(x for x in s["shots"] if name.endswith(f"@{x['id']}.png"))
            jobs[f"stage:{x['location']}@{x['id']}"] = lambda x=x: draw_stage(p, s, x) if not stage_path(p, x).exists() else stage_path(p, x)
    if not p.path("cover.png").exists() and s.get("cover"):
        jobs["cover"] = lambda: cover(p)
    results = _parallel(jobs, workers)
    if any(not isinstance(result, Exception) for result in results.values()) or not results:
        results["sheet"] = contact_sheet(p)
    return results


def contact_sheet(p: Project) -> Path:
    """Plates, staging masters, keyframes and cover side by side with labels (review/keyframes.jpg)."""
    s = p.script()
    items = [(p.path("plates", f"{l['id']}.png"), f"plate {l['id']}") for l in s.get("locations", [])]
    items += [(p.path("masters", f"{l['id']}.png"), f"master {l['id']}") for l in s.get("locations", [])]
    items += [(p.path(n), n.split("/")[1][:-4]) for n in stage_files(s)]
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
              f"high contrast, dramatic. {SCALE}\nReference images:\n{legend}\n{c.get('prompt', '')}\n"
              f"Large bold Chinese title text exactly 「{c.get('title', '')}」"
              + (f" and a smaller subtitle 「{c.get('subtitle')}」" if c.get("subtitle") else "")
              + ", heavy sans-serif, white or gold with thick dark outline, perfectly legible, no other text, no watermark.")
    write(p.path("cover.prompt.txt"), prompt)
    return _draw(p, "cover", prompt, refs, dst)


# ---------------------------------------------------------------- clips

# Seedance 2.6 takes 4-30 s, so every take of the pipeline -- auto group, manual group or solo -- is 4-30 s.
GEN_MIN_SECONDS, GEN_MAX_SECONDS = 4, 30
GROUP_MAX_SECONDS = 30
RESOLUTION = "720p"        # generated at 720p; the cut upscales every clip 2x (boomer.drama.upscale) to 2K
MODEL = "seedance-2.6"     # in the take fingerprint: a changed model or resolution never resumes an old job

# Every Seedance 2.6 take runs in 参考图片 mode: the take is given the people's character sheets (three views and a face),
# the location's plate and staging master and the keyframes it has, all named in the prompt, and keeps to them from
# start to end. The first-frame mode is not used: it starts the take on the drawn keyframe's pixels, and the take
# keeps that image's over-sharp, noisy look, so the shot's look jumps against the rest of the film.
NO_MODE = "首帧模式已停用，所有片段都用参考图片模式，删掉 mode 字段（要单拍写 \"solo\": true）"


def _spoken_seconds(shot: dict) -> float:
    return sum(creative.chars(d["line"]) for d in shot.get("dialogue", [])) / 4.0


def gen_seconds(shot: dict) -> int:
    """A solo take gets a beat after the action. An explicit duration takes precedence."""
    if shot.get("gen_seconds"):
        return int(shot["gen_seconds"])
    planned = math.ceil(max(float(shot.get("seconds", 2.5)), _spoken_seconds(shot)))
    return max(GEN_MIN_SECONDS, planned + 1 if planned < GEN_MAX_SECONDS else planned)


def _style_tail(shots: list[dict], multi: bool = False) -> str:
    parts = ["写实真人短剧，动作连贯，保留现场环境音，画面无字幕。"]
    if any(x.get("cast") for x in shots):
        parts.append("表情、眼神和手势跟着情绪变化，听的人自然反应。")
    if any(x.get("dialogue") for x in shots):
        parts.append("普通话同期声，口型同步，对话紧凑清楚。")
        if multi:
            parts.append("每句台词在所属镜头内说完。")
        if any(d.get("at") for x in shots for d in x.get("dialogue", [])):
            parts.append("每句在标注的时间开口，镜头一直不切，用推拉摇移跟着说话的人。")
    else:
        parts.append("全程无台词。")
    return "".join(parts)


def must_show(shot: dict) -> str:
    return f"本镜拍清楚{shot['must_show']}。" if shot.get("must_show") else ""


def voice_note(s: dict, shots: list[dict]) -> str:
    """Use only the voices of the characters speaking in this take."""
    cast = {c["id"]: c for c in s.get("cast", [])}
    speakers = dict.fromkeys(d.get("who") for x in shots for d in x.get("dialogue", []))
    voices = [f"{c.get('look_zh') or c.get('name') or who}用{c['voice']}"
              for who in speakers if (c := cast.get(who, {})).get("voice")]
    return "；".join(voices) + "，全段保持各自的声线。" if voices else ""


def shot_action(s: dict, shot: dict) -> str:
    """Write dialogue once. Older scripts can still place quoted lines directly inside the action."""
    prompt = shot.get("video_prompt", "")
    quoted = [creative.spoken(m[1]) for m in creative.QUOTED.finditer(prompt)]
    names = {c["id"]: c.get("look_zh") or c.get("name") or c["id"] for c in s.get("cast", [])}
    parts = [must_show(shot), prompt]
    for d in shot.get("dialogue", []):
        line = creative.spoken(d["line"])
        if line in quoted:
            quoted.remove(line)
            continue
        who = names.get(d.get("who")) or d.get("speaker") or "画面中的人"
        when = f"{d['at'][0]:g}–{d['at'][1]:g}秒，" if d.get("at") else ""
        parts.append(f"{when}{who}{d.get('emotion', '')}说：“{d['line']}”")
    for field, label in (("background", "背景"), ("acting", "表演"), ("end_state", "结束时"),
                         ("changes", "本镜造成的持久变化，之后一直保持，不复原")):
        if shot.get(field):
            parts.append(f"{label}：{shot[field]}")
    return " ".join(filter(None, parts))


def reference_images(p: Project, s: dict, shots: list[dict], solo: bool = False) -> list[tuple[Path, str, bool]]:
    """A take's images in upload order: (path, what the prompt calls it, whether it was generated and
    so needs a viewer's note). The people's character sheets come first, then the location's plate and staging
    master, then each shot's keyframe; a solo reshoot without one uses its current clip's opening."""
    cast = _cast_map(p, {"cast": [c for c in s.get("cast", []) if c.get("asset")]})
    images = []
    for who in dict.fromkeys(w for x in shots for w in x.get("cast", []) if w in cast):
        c = cast[who]
        images.append((c["path"], f"{c['look_zh']}（{c['name']}）的定妆照（三视图和脸部特写），脸、发型、体型和服装都照这张，"
                       "图里手上拿的东西不用带", False))
    location = shots[0].get("location")
    if location:
        staged = any(stage_changes(s, x) or x.get("changes") for x in shots)
        plate = p.path("plates", f"{location}.png")
        if plate.exists():
            images.append((plate, "这个地点的空景，场地布局、陈设、光线和色调都照这张"
                           + ("（只是开场的布局，后面的变化以状态母版为准）" if staged else ""), True))
        order = [x["id"] for x in shots]
        for path in dict.fromkeys(current_master(p, s, x) for x in shots):
            if not path.exists():
                continue
            if "@" not in path.name:
                text = ("这个地点的站位母版，每个人站在哪、朝哪边、谁高谁矮，门窗和主要道具在哪都照这张，只出现镜头里写到的人"
                        if not staged else "这个地点开场时的站位母版，每个人站在哪、朝哪边、门窗和主要道具在哪都照这张，"
                        "只出现镜头里写到的人")
            else:
                sid = path.stem.split("@", 1)[1]
                change = next(x["changes"] for x in s["shots"] if x["id"] == sid)
                when = (f"镜头{order.index(sid) + 1}之后" if sid in order
                        else "这段之前" if len(shots) > 1 else "这个镜头之前")
                users = [k for k, x in enumerate(shots, 1) if current_master(p, s, x) == path]
                since = f"，镜头{users[0]}起照这张" if len(shots) > 1 else "，照这张"
                text = (f"{when}的场景状态母版（{change}）{since}：墙、家具、道具和人物的位置都以这张为准，"
                        "这个变化一直保持，不复原，只出现镜头里写到的人")
            images.append((path, text, True))
    for k, x in enumerate(shots, 1):
        frame = p.path("keyframes", f"{x['id']}.png")
        if not frame.exists() and solo:
            frame = opening_frame(p, x["id"])
        if frame and frame.exists():
            images.append((frame, f"镜头{k}的构图" if len(shots) > 1 else "这个镜头开头的构图", True))
    return images


def reference_legend(images: list[tuple[Path, str, bool]]) -> str:
    if not images:
        return ""
    return ("；".join(f"[图片{n}]是{text}" for n, (_, text, _) in enumerate(images, 1))
            + "。全程人物外观和场景都照参考图，不换地方，不换衣服。")


def video_prompt(p: Project, s: dict, shot: dict, images: list | None = None) -> str:
    """The prompt of a shot generated alone; `images` are its reference images (reference_images)."""
    parts = [reference_legend(reference_images(p, s, [shot]) if images is None else images)]
    loc = next((l for l in s.get("locations", []) if l.get("id") == shot.get("location")), {})
    if not shot.get("background") and loc.get("background_motion"):
        parts.append(loc["background_motion"])
    parts += [shot.get("shot"), shot.get("camera"), shot_action(s, shot), voice_note(s, [shot]), _style_tail([shot])]
    return "\n".join(filter(None, parts))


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
    otherwise consecutive shots in the same location join up to GROUP_MAX_SECONDS. A shot with
    "solo": true or timed lines (one_take) is generated alone."""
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
        for x in shots:
            alone = bool(x.get("solo")) or one_take(x)
            g = groups[-1] if groups else None
            if (g and not alone and not g["alone"] and x.get("location") == g["shots"][0].get("location")
                    and sum(map(shot_window, g["shots"])) + shot_window(x) <= GROUP_MAX_SECONDS):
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


def group_prompt(p: Project, s: dict, g: dict, images: list | None = None) -> str:
    """One prompt for several shots: the shared space first, then each shot with its time, size, move, action and
    lines; `images` are the group's reference images (reference_images)."""
    shots = g["shots"]
    total, spans = group_timing(shots)
    loc = next((l for l in s.get("locations", []) if l.get("id") == shots[0].get("location")), {})
    head = [f"{total} 秒连续短剧，共 {len(shots)} 镜，按标注时间硬切。"
            "同一场景连续拍摄，机位变化时人物站位、衣着、光线和道具状态接得上。"]
    head.append(reference_legend(reference_images(p, s, shots) if images is None else images))
    voices = voice_note(s, shots)
    if voices:
        head.append(voices)
    prior = stage_changes(s, shots[0])
    inside = [(k, x["changes"]) for k, x in enumerate(shots, 1) if x.get("changes")]
    if loc.get("blocking"):
        head.append(f"{'开场站位' if prior or inside else '固定站位'}：{loc['blocking']}")
    if prior or inside:
        head.append("持久变化：变化一旦发生就一直保持，后面的镜头不复原，切回全景也一样。"
                    + "".join(f"这段开始前已经{text}。" for _, text in prior)
                    + "".join(f"镜头{k}结束时{text}，镜头{k + 1}起保持。" if k < len(shots) else f"镜头{k}结束时{text}。"
                              for k, text in inside))
    if loc.get("background_motion"):
        head.append("这个地点的背景：" + loc["background_motion"])
    body = []
    for k, (x, (a, b)) in enumerate(zip(shots, spans), 1):
        part = f"镜头{k}（{a:g}–{b:g}秒）：{x.get('shot', '')}"
        if x.get("camera"):
            part += f"，运镜：{x['camera']}"
        body.append(part + "。" + shot_action(s, x))
    return "\n".join(head + body + [_style_tail(shots, multi=True)])


def group_problems(s: dict) -> list[str]:
    """Clip groups that cannot work: unknown or out-of-order shots, two locations, too long for one generation."""
    problems, order = [], [x["id"] for x in s.get("shots", [])]
    seen = set()
    for g in s.get("clip_groups") or []:
        ids = list(g) if isinstance(g, list) else list(g.get("shots", []))
        if not ids:
            problems.append("empty clip group")
            continue
        if isinstance(g, dict) and "mode" in g:
            problems.append(f"clip group {ids}: {NO_MODE}")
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
        if total > GEN_MAX_SECONDS:
            problems.append(f"clip group {g['id']}: {total}s exceeds the {GEN_MAX_SECONDS}s generation limit")
    return problems


def needed_keyframes(s: dict) -> set:
    """Shots whose keyframe a clip uses: the first shot of every group, and each later shot that has its own
    keyframe_prompt (a composition worth pinning)."""
    out = set()
    for g in clip_groups(s):
        out.add(g["shots"][0]["id"])
        out |= {x["id"] for x in g["shots"][1:] if x.get("keyframe_prompt")}
    return out


def split_group(p: Project, g: dict, src: Path) -> dict:
    """Cut a group clip into clips/<shot>.mp4 at its hard cuts (frame-difference spikes) near the planned times.
    Each shot gets clips/<shot>.src.json; a planned cut with no spike nearby is used as planned and reported."""
    shots = g["shots"]
    total, spans = group_timing(shots)
    fps = media.fps(src)
    diffs = media.motion(src)
    n_frames = len(diffs)
    peaks = media.cut_peaks(diffs)
    if n_frames < len(shots):
        raise ValueError(f"{g['id']}: only {n_frames} frames for {len(shots)} shots")
    cuts, report = [0], []
    for k, (a, _) in enumerate(spans[1:], 1):
        want = round(a * fps)
        # Leave a frame for each remaining shot even if the service returned a short take.
        last = n_frames - (len(shots) - k)
        radius = min(1.5, (a - spans[k - 1][0]) / 2, (spans[k][1] - a) / 2) * fps
        near = [i for i in peaks if cuts[-1] < i <= last and abs(i - want) <= radius]
        if near:
            i = min(near, key=lambda i: abs(i - want))
            report.append({"cut": k, "planned": a, "found": round(i / fps, 3), "diff": round(diffs[i], 1)})
        else:
            i = max(cuts[-1] + 1, min(last, want))
            report.append({"cut": k, "planned": a, "found": None})
            _log(f"{p.name} {g['id']}: no hard cut near {a:.2f}s (before {shots[k]['id']}); split at the planned time -- check it")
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
    for suffix in (".qa.json", ".sheet.jpg", ".audio.wav", ".asr.json"):
        clip.with_suffix(suffix).unlink(missing_ok=True)


QA_WORKERS = 6      # local FFmpeg work per landed group; only the remote generations run wide


def _selected_groups(p: Project, s: dict, only: list[str] | None, solo: bool) -> list[dict]:
    groups = [{"id": x["id"], "shots": [x]} for x in s["shots"]] if solo else clip_groups(s)
    selected = set(only or [])
    return [g for g in groups if not selected or any(x["id"] in selected for x in g["shots"])]


def clips_many(projects: list[Project], only: list[str] | None = None, force: bool = False, workers: int = 0,
               solo: bool = False, check: bool = True) -> dict:
    """Shoot the selected groups of several projects from one queue: a free slot takes the next group of any
    project, so no project waits behind another and no slot idles while work is left. workers=0 runs every group
    at once (Lumos has no concurrency cap). Listening prep starts as soon as each group lands, including cached
    takes. Returns {project folder: {group id or "qa:<shot>": result or Exception}}."""
    plans = []
    for p in projects:
        s = p.script()
        p.path("clips", "groups").mkdir(parents=True, exist_ok=True)
        plans.append((p, s, _selected_groups(p, s, only, solo)))
    owner = {}

    def name(p: Project, key: str) -> str:
        label = f"{p.name}/{key}" if len(projects) > 1 else key
        owner[label] = (p, key)
        return label

    qa_futures, qa_lock = {}, threading.Lock()

    def shoot(p: Project, s: dict, g: dict):
        result = None
        if force or any(not p.path("clips", f"{x['id']}.mp4").exists() for x in g["shots"]):
            result = _shoot(p, s, g, force)
        if check:
            with qa_lock:
                for x in g["shots"]:
                    qa_futures[qa_pool.submit(qa_one, p, x)] = name(p, f"qa:{x['id']}")
        return result

    total = sum(len(groups) for _, _, groups in plans)
    with cf.ThreadPoolExecutor(max_workers=QA_WORKERS) as qa_pool:
        with cf.ThreadPoolExecutor(max_workers=max(1, workers or total)) as pool:
            jobs = {pool.submit(shoot, p, s, g): name(p, g["id"]) for p, s, groups in plans for g in groups}
            results = _gather(jobs)
    results.update(_gather(qa_futures))
    out = {p.dir: {} for p in projects}
    for label, result in results.items():
        p, key = owner[label]
        if result is not None:
            out[p.dir][key] = result
    return out


def clips(p: Project, only: list[str] | None = None, force: bool = False, workers: int = 0, solo: bool = False,
          check: bool = True) -> dict:
    """One project's clips_many."""
    return clips_many([p], only, force, workers, solo, check)[p.dir]


def opening_frame(p: Project, sid: str) -> Path | None:
    """The opening of the shot's current clip as a still (clips/<shot>.first.png), or None without a clip: a solo
    re-shoot that starts from it keeps the people, costumes, props and staging its clip group gave the shot."""
    clip = p.path("clips", f"{sid}.mp4")
    if not clip.exists():
        return None
    start = media.motion_stats(clip)["start"]
    dst = p.path("clips", f"{sid}.first.png")
    media.run([media.FFMPEG, "-v", "error", "-y", "-ss", f"{start + 0.08:.3f}", "-i", clip, "-frames:v", "1",
               "-update", "1", dst])
    return dst


def check_references(p: Project, location: str | None, frames: list[Path]) -> None:
    """Only a viewer can judge physical scale. Bind their observations to the actual images used."""
    images = list(frames)
    if location and frames:
        for folder in ("plates", "masters"):
            path = p.path(folder, f"{location}.png")
            if path.exists():
                images.append(path)
    images = list(dict.fromkeys(images))
    if not images:
        return
    notes = read(p.path("review", "references.json"), {})
    pending = []
    for path in images:
        name = path.relative_to(p.dir).as_posix()
        record = notes.get(name) or {}
        if not record.get("note", "").strip() or record.get("sha256") != hashlib.sha256(path.read_bytes()).hexdigest():
            pending.append(name)
    if pending:
        names = ", ".join(repr(name) for name in pending)
        raise ValueError(f"参考图待检查，尚未提交：{names}。用 refs {p.name} 列出后打开原图，核对人和物比例是否真实"
                         f"协调、表情和遮挡是否自然，合格后用 note-refs {p.name} 记录依据并重跑 clips。")


def _shoot(p: Project, s: dict, g: dict, force: bool) -> Path | dict:
    """Submit a single shot or a timed group with the same resume and download semantics."""
    from lumos_api import lumos
    shots = g["shots"]
    solo = len(shots) == 1
    seconds, _ = group_timing(shots)
    if not GEN_MIN_SECONDS <= seconds <= GEN_MAX_SECONDS:
        raise ValueError(f"{g['id']}: {seconds}s is outside the {GEN_MIN_SECONDS}–{GEN_MAX_SECONDS}s generation range")
    first = shots[0]
    # A forced take that replaces existing clips is a quality reshoot of each of those shots.
    reworked = [x["id"] for x in shots if force and p.path("clips", f"{x['id']}.mp4").exists()]
    for x in shots:      # the stage masters of earlier changes, so no shot falls back to the opening layout
        if x.get("cast"):
            _ensure_stage(p, s, x)
    # The opening keyframe is drawn when missing, except for a solo reshoot, which starts from its clip.
    if not p.path("keyframes", f"{first['id']}.png").exists() and first.get("keyframe_prompt") and not (
            solo and p.path("clips", f"{first['id']}.mp4").exists()):
        draw_keyframe(p, s, first)
    images = reference_images(p, s, shots, solo)
    if not images:
        draw_keyframe(p, s, first)      # without a keyframe_prompt this says what to add
        images = reference_images(p, s, shots, solo)
    if len(images) > lumos.SEEDANCE_LIMITS["images"]:
        raise ValueError(f"{g['id']}: {len(images)} reference images, Seedance 2.6 takes at most "
                         f"{lumos.SEEDANCE_LIMITS['images']} -- split this group")
    refs = [path for path, _, _ in images]
    generated = [path for path, _, made in images if made]

    prompt = video_prompt(p, s, first, images) if solo else group_prompt(p, s, g, images)
    folder = p.path("clips") if solo else p.path("clips", "groups")
    dst = folder / f"{g['id']}.mp4"
    write(dst.with_suffix(".prompt.txt"), prompt)
    aspect = p.brief["aspect"]

    def submit():
        # Resuming an existing job never calls submit, even for projects made before reference review.
        check_references(p, first.get("location"), generated)
        spent = [sid for sid in reworked if p.state().get(f"reshoot:{sid}", 0) >= QUALITY_RESHOOTS]
        if spent:
            raise ValueError(f"{'、'.join(spent)} 已质量返工 {QUALITY_RESHOOTS} 次，达到上限，未提交。回到脚本、分镜或参考图"
                             f"找原因，再请用户决定是否继续（计数在 state.json 的 reshoot:<镜号>）。")
        uploaded = [_upload(r, "image-to-video") for r in refs]
        return lumos.submit_seedance_reference(prompt, uploaded, duration=seconds, aspect_ratio=aspect,
                                               resolution=RESOLUTION)

    fp = _fingerprint(prompt, seconds, MODEL, RESOLUTION, "reference", aspect, *(_content(r) for r in refs))
    _wait_download(p, f"clip:{g['id']}", submit, dst, fingerprint=fp, reroll=force)
    result = split_group(p, g, dst) if not solo else dst
    if solo:
        dst.with_suffix(".src.json").unlink(missing_ok=True)
        _discard_review(dst)
    for sid in reworked:
        p.remember(f"reshoot:{sid}", p.state().get(f"reshoot:{sid}", 0) + 1)
    return result


# ---------------------------------------------------------------- QA

def qa_one(p: Project, shot: dict, force: bool = False) -> dict:
    result = dialogue.prepare(p, shot, force=force)
    _log(f"{p.name} {shot['id']} {dialogue.status(result)}  {result['sheet']}  {result['audio'] or ''}")
    return result


def qa(p: Project, only: list[str] | None = None, force: bool = False, workers: int = 6) -> dict:
    """Review existing clips without submitting any new work."""
    jobs = {}
    for shot in p.script()["shots"]:
        sid = shot["id"]
        if (only and sid not in only) or (not only and not p.path("clips", f"{sid}.mp4").exists()):
            continue
        jobs[sid] = lambda shot=shot: qa_one(p, shot, force)
    return _parallel(jobs, workers)
