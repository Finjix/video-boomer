"""Reference stills: pictures Nano Banana 3 (on Lumos) draws only where a script asks for one -- a place, how big
something is next to the people, the state after a change, a special prop -- because the video model gets it wrong
from words alone, or would hardly get right (fine detail). The agent asks for one in the script, and judges each
generated image (one at a time) on its board, with clues from the faces against the character sheets and drawn text:
accepted, or drawn again. Only an accepted still that still matches the script goes to the takes of its shots, as one
more reference image beside the sheets, stage diagrams and relay frames.

  script.json "stills": [{"id", "prompt", "use", "shots", "cast"?, "stills"?, "from"?}]
  stills/<id>.png         the image the takes get stills/<id>.board.jpg   the image beside its references, with clues
  stills/<id>.json        the record              stills/<id>.prompt.txt  the prompt it was drawn from
  stills/<id>.from.png    the clip frame a "from" still is drawn over
"""
from __future__ import annotations

import concurrent.futures as cf
import os
import re
import shutil
from pathlib import Path

from boomer.drama import render
from boomer.drama.project import Project, read, write

MODEL = "nano-banana-3"            # in the fingerprint: another model never reuses an old image
RESOLUTION = "2K"                  # about 2700x1500 at 16:9 (2720x1530 and 2752x1536 seen); the takes get a JPEG copy
MAX_DRAWS = 5                      # generations of one still from the same prompt and references: then change them
MAX_CAST = 4                       # character sheets per still: Nano Banana keeps at most 4 people consistent
MAX_REFS = 14                      # reference images per still
FIELDS = {"id", "prompt", "use", "shots", "cast", "stills", "from"}
ID = re.compile(r"^[A-Za-z0-9_-]+$")
FROM = re.compile(r"^(?P<shot>[^@\s]+)(?:@(?P<t>\d+(?:\.\d+)?))?$")
PHOTO = ("真实摄影的电影剧照，像用电影摄影机实拍的一帧：自然的皮肤质感和真实的材质细节，干净、不油腻，不过度锐化、不磨皮，"
         "没有塑料感、CG 感、噪点和脏污的色块。")


def entries(s: dict) -> list[dict]:
    value = s.get("stills")
    return [x for x in value if isinstance(x, dict)] if isinstance(value, list) else []


def for_shots(s: dict, shots: list[dict]) -> list[dict]:
    """The stills a take of `shots` is given, in script order."""
    ids = {x["id"] for x in shots}
    return [st for st in entries(s) if ids.intersection(st.get("shots") or [])]


def path(p: Project, sid: str) -> Path:
    return p.path("stills", f"{sid}.png")


def _record_path(p: Project, sid: str) -> Path:
    return p.path("stills", f"{sid}.json")


def parse_from(value: str) -> tuple[str, float | None]:
    m = FROM.match(value)
    return m["shot"], (float(m["t"]) if m["t"] is not None else None)


def drawn_from(s: dict) -> dict[str, dict[str, str]]:
    """{still id: {shot: the still (itself or one it builds on, at any depth) drawn over a frame of that shot}}: the
    clips a still waits for. Only well-formed entries; `problems` reports the rest."""
    out: dict[str, dict[str, str]] = {}
    for st in entries(s):
        if not isinstance(st.get("id"), str):
            continue
        mine: dict[str, str] = {}
        deps = st.get("stills")
        for dep in deps if isinstance(deps, list) else []:
            if isinstance(dep, str):
                mine.update(out.get(dep, {}))
        source = st.get("from")
        if isinstance(source, str) and FROM.match(source):
            mine[parse_from(source)[0]] = st["id"]
        out.setdefault(st["id"], mine)
    return out


def problems(s: dict) -> list[str]:
    """Input errors in the script's stills."""
    value = s.get("stills")
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(x, dict) for x in value):
        return ["stills must be a list of objects"]
    order = [x["id"] for x in s.get("shots", [])]
    cast = {c["id"]: c for c in s.get("cast", [])}
    errors, seen = [], []
    waits = drawn_from(s)
    for st in value:
        sid = st.get("id")
        if not isinstance(sid, str) or not ID.match(sid):
            errors.append(f"still {sid!r}: id must be letters, digits, - or _ (it names the files)")
            continue
        where = f"still {sid}"
        if sid in seen:
            errors.append(f"{where}: duplicate id")
        errors += [f"{where}: unknown field {key!r}" for key in sorted(set(st) - FIELDS)]
        for key in ("prompt", "use"):
            if not isinstance(st.get(key), str) or not st[key].strip():
                errors.append(f"{where}: {key} must say in words " + (
                    "what the picture shows" if key == "prompt" else
                    "what the takes copy from it (the size of a prop, where people stand, the state after a change)"))
        shots = st.get("shots")
        if not (isinstance(shots, list) and shots and all(isinstance(x, str) for x in shots)):
            errors.append(f"{where}: shots must list the shots whose takes get it")
            shots = []
        errors += [f"{where}: unknown shot {x}" for x in shots if x not in order]
        people = st.get("cast", [])
        if not (isinstance(people, list) and all(isinstance(x, str) for x in people)):
            errors.append(f"{where}: cast must be a list of cast ids")
            people = []
        for who in people:
            if who not in cast:
                errors.append(f"{where}: unknown cast {who}")
            elif not cast[who].get("asset"):
                errors.append(f"{where}: {who} has no character sheet (asset) to draw from")
        if len(people) > MAX_CAST:
            errors.append(f"{where}: {len(people)} people; Nano Banana keeps at most {MAX_CAST} consistent -- "
                          "leave the others out of the still")
        deps = st.get("stills", [])
        if not (isinstance(deps, list) and all(isinstance(x, str) for x in deps)):
            errors.append(f"{where}: stills must be a list of earlier still ids")
            deps = []
        errors += [f"{where}: stills {x!r} must be a still listed before it" for x in deps if x not in seen]
        source = st.get("from")
        if source is not None:
            if not isinstance(source, str) or not FROM.match(source):
                errors.append(f"{where}: from must be a shot id, or shot@seconds into its clip (S06@2.5)")
            else:
                shot, _ = parse_from(source)
                if shot not in order:
                    errors.append(f"{where}: from: unknown shot {shot}")
        for shot, via in waits.get(sid, {}).items():        # its own from, and those of the stills it builds on
            if shot in order and any(
                    x in order and order.index(x) <= order.index(shot) for x in shots):
                errors.append(f"{where}: from {shot} must come before every shot that gets the still" if via == sid else
                              f"{where}: builds on {via}, drawn over a frame of {shot}, so {shot} must come before "
                              "every shot that gets it")
        if len(people) + len(deps) + (source is not None) > MAX_REFS:
            errors.append(f"{where}: more than {MAX_REFS} reference images")
        seen.append(sid)
    return errors


# ---------------------------------------------------------------- what a still is drawn from

class NotReady(ValueError):
    """A still cannot be drawn yet: a still it builds on is not accepted, or the clip it edits is not shot."""


def _sources(p: Project, s: dict, st: dict) -> list[dict]:
    """The still's reference images: {"path", "text", "part" (what the fingerprint holds), "kind"}. The frame of a
    "from" still is named but not extracted here (`part` is the clip's content and the moment)."""
    names = render._who(s)
    cast = {c["id"]: c for c in s.get("cast", [])}
    out = []
    for who in st.get("cast", []):
        c = cast[who]
        sheet = p.asset_path(c["asset"])
        out.append({"path": sheet, "kind": "sheet", "part": render._content(sheet), "label": f"{c.get('name') or who}定妆照",
                    "text": f"{names[who]}（{c.get('name') or who}）的定妆照：脸、发型、体型和衣着照这张；定妆照里的排版、"
                            "文字说明、表情小图和手上拿的东西不要画进来"})
    stills = {x["id"]: x for x in entries(s)}
    for dep in st.get("stills", []):
        ready, why = status(p, s, stills[dep])
        if not ready:
            raise NotReady(f"still {st['id']} builds on {dep}, which is not ready ({why}): make {dep} usable first")
        out.append({"path": path(p, dep), "kind": "still", "part": render._content(path(p, dep)), "label": f"参考照 {dep}",
                    "text": f"参考照 {dep}：{stills[dep]['use']}照这张"})
    if st.get("from"):
        shot, t = parse_from(st["from"])
        clip = p.path("clips", f"{shot}.mp4")
        if not clip.exists():
            raise NotReady(f"still {st['id']} is drawn over a frame of {shot}, which has no clip yet: shoot {shot} first")
        out.append({"path": p.path("stills", f"{st['id']}.from.png"), "kind": "from", "shot": shot, "t": t,
                    "label": f"{shot} 的一帧（在上面改）",
                    "part": f"{render._content(clip)}@{'end' if t is None else t}",
                    "text": f"片中镜头 {shot} 的一帧：在这张画面上改，下面没写到要改的人、陈设、光线、机位和构图都保持原样"})
    return out


def image_prompt(p: Project, s: dict, st: dict, refs: list[dict]) -> str:
    aspect = p.brief["aspect"]
    lines = [PHOTO]
    if refs:
        lines.append("；".join(f"[图片{n}]是{r['text']}" for n, r in enumerate(refs, 1)) + "。")
    if not st.get("from"):
        places = {x.get("location") for x in s.get("shots", []) if x["id"] in st["shots"]}
        if len(places) == 1 and (place := render.stage.location_of(s, places.pop()).get("place")):
            lines.append(f"地点：{place}")
    if s.get("style"):
        lines.append(f"画面风格：{s['style']}")
    lines.append(st["prompt"].strip())
    lines.append(f"{'横' if aspect == '16:9' else '竖'}构图（{aspect}）。{render.SCALE}{render.NO_TEXT}"
                 + (render.VERTICAL_SAFE if aspect == "9:16" else ""))     # the takes copy the still's composition
    return "\n".join(lines)


def fingerprint(p: Project, s: dict, st: dict, refs: list[dict] | None = None) -> str:
    refs = _sources(p, s, st) if refs is None else refs
    return render._fingerprint(MODEL, RESOLUTION, p.brief["aspect"], image_prompt(p, s, st, refs),
                               *(r["part"] for r in refs))


def status(p: Project, s: dict, st: dict) -> tuple[bool, str]:
    """(ready, why not): a still is ready once the image of the current script and references was looked at and
    accepted (`stills NAME --ok ID`), and stills/<id>.png is still that image."""
    rec = read(_record_path(p, st["id"]), {})
    try:
        current = fingerprint(p, s, st)
    except NotReady as error:
        return False, str(error)
    if not rec.get("content"):
        return False, "not generated yet"
    if rec.get("fingerprint") != current:
        return False, "the script or a reference image changed since it was generated: generate it again"
    if not path(p, st["id"]).exists() or render._content(path(p, st["id"])) != rec["content"]:
        return False, "the image changed after it was generated: generate it again"
    if not rec.get("ok"):
        return False, "generated, not checked yet"
    return True, "checked and accepted"


# ---------------------------------------------------------------- generating, checking, accepting

def snapshot(still: Path, dst: Path) -> Path:
    """A take's own JPEG copy of the still it is given (what it was shot from, after later redraws too)."""
    from PIL import Image
    dst.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(still) as im:
        im.convert("RGB").save(dst, "JPEG", quality=92)
    return dst


def _frame(p: Project, ref: dict) -> None:
    """Extract the clip frame a "from" still is drawn over: the given moment, else the clip's clean end."""
    dst = ref["path"]
    dst.parent.mkdir(parents=True, exist_ok=True)
    if ref["t"] is not None:
        render._grab(p.path("clips", f"{ref['shot']}.mp4"), ref["t"], dst)
        return
    frame, _ = render.relay_frame(p, ref["shot"], "end")
    if frame is None:
        raise NotReady(f"{ref['shot']} has no clean end frame to draw over: give from a moment (shot@seconds)")
    shutil.copyfile(frame, dst)


def _scaled(image):
    """A copy with its short side at 720 px, the frame size the detectors' thresholds are set for."""
    import cv2
    h, w = image.shape[:2]
    k = 720 / min(h, w)
    return image if abs(k - 1) < 0.01 else cv2.resize(image, (round(w * k), round(h * k)), interpolation=cv2.INTER_AREA)


def hints(p: Project, s: dict, st: dict, image: Path) -> tuple[list[str], list[list[int]]]:
    """Clues on a generated still, and boxes to draw on the board (720p coordinates): a cast member whose face is not
    found, faces like nobody on the sheets, text in the picture and text on or behind people (costume prints from
    the sheets included). Only clues: the image itself is what is judged."""
    if os.environ.get("VIDEO_BOOMER_VISION", "1") == "0":
        return ["人脸和文字检测已关（VIDEO_BOOMER_VISION=0）：认人和找字全靠眼睛看"], []
    from boomer.drama import faces, glyphs
    names = render._who(s)
    cast = {c["id"]: c for c in s.get("cast", [])}
    out, boxes = [], []
    try:
        image = _scaled(faces.read_image(image))
        sheets = {who: p.asset_path(cast[who]["asset"]) for who in st.get("cast", [])}
        own, prints = faces.gallery(sheets)
        found = faces.scan([(0.0, image)], own, prints)
        for who in st.get("cast", []):
            best = max((f["sim"] for f in found if f["near"] == who), default=None)
            if not any(f["who"] == who for f in found):
                out.append(f"没认出{names[who]}的脸" + (f"（最像 {best:.2f}）" if best is not None else "（没找到像的脸）")
                           + "：对照定妆照看是不是本人")
        strangers = [f for f in found if f["who"] is None and not f["print"] and f["sim"] < faces.STRANGER]
        if strangers:
            out.append(f"{len(strangers)} 张脸不像任何定妆照：看是不是多出来的人" if st.get("cast") else
                       f"画面里有 {len(strangers)} 张脸：没给定妆照，看是不是需要的人")
            boxes += [f["box"] for f in strangers]
        people = [f["box"] for f in found]
        height, width = image.shape[:2]
        texts = [t["box"] for t in glyphs.detect(image) if t["score"] >= glyphs.SURE
                 and max(t["box"][2], t["box"][3]) >= glyphs.MIN_HEIGHT * height
                 and (glyphs.subtitle_like(t["box"], width, height)        # as glyphs.scan: window panes and
                      or max(t["box"][2], t["box"][3]) >= glyphs.LINE * min(t["box"][2], t["box"][3]))]   # tiles are not
        worn = [b for b in texts if glyphs.on_person(b, people)]
        loose = [b for b in texts if b not in worn]
        if loose:
            out.append(f"可能有字 {len(loose)} 处（对照图上框出）：脚本没写明的字要重新生成")
        if worn:
            out.append(f"人身上或身后可能有字 {len(worn)} 处（框出）：定妆照上就有的印花不算，看是不是乱码")
        boxes += texts
    except (RuntimeError, OSError, ValueError) as error:
        out.append(f"人脸和文字检测没运行（{error}）：认人和找字全靠眼睛看")
    return out, boxes


def _board(p: Project, st: dict, refs: list[dict], image: Path, clues: list[str], boxes: list, out: Path) -> Path:
    """Every reference (wrapped onto as many rows as they need) over the image, with its clues and boxes. For layout,
    size, people and text; texture is judged on the full-size image."""
    from PIL import Image, ImageDraw, ImageFont
    font = ImageFont.truetype(str(render.stage.FONT), 26)
    width, pad = 1440, 12
    thumbs = []
    for r in refs:
        with Image.open(r["path"]) as im:
            im = im.convert("RGB")
            thumbs.append((im.resize((min(width, max(1, round(im.width * 240 / im.height))), 240)), r["label"]))
    shelf, x = [[]], 0                           # rows of reference thumbnails
    for im, _ in thumbs:
        if shelf[-1] and x + im.width > width:
            shelf.append([])
            x = 0
        shelf[-1].append((im, x))
        x += im.width + pad
    head = f"{st['id']} 的参考：" + "、".join(label for _, label in thumbs)
    head = [head[i:i + 52] for i in range(0, len(head), 52)]
    with Image.open(image) as im:
        im = im.convert("RGB")
    k = min(width / im.width, 1100 / im.height)                  # a vertical still stays on one screen
    big = im.resize((round(im.width * k), round(im.height * k)))
    draw = ImageDraw.Draw(big)
    scale = big.width / (720 * im.width / min(im.width, im.height))
    for x, y, w, h in boxes:
        draw.rectangle([x * scale, y * scale, (x + w) * scale, (y + h) * scale], outline="#ff3030", width=4)
    label = "参考照：" + ("；".join(clues) or "没有自动提示")
    label = [label[i:i + 52] for i in range(0, len(label), 52)]
    height = ((34 * len(head) + 10 + (240 + pad) * len(shelf)) if thumbs else 0) + big.height + 34 * len(label) + 10
    board = Image.new("RGB", (width, height), "#202020")
    draw = ImageDraw.Draw(board)
    y = 0
    if thumbs:
        for line in head:
            draw.text((pad, y + 6), line, fill="white", font=font)
            y += 34
        y += 10
        for row in shelf:
            for im, x in row:
                board.paste(im, (x, y))
            y += 240 + pad
    for line in label:
        draw.text((pad, y + 6), line, fill="white", font=font)
        y += 34
    board.paste(big, (0, y + 10))
    board.save(out, "JPEG", quality=88)
    return out


def generate_one(p: Project, s: dict, st: dict, force: bool = False) -> dict:
    """Generate (or reuse) one still, check it and draw its board. Returns the record."""
    from lumos_api import lumos
    refs = _sources(p, s, st)
    fp = fingerprint(p, s, st, refs)
    rec_path = _record_path(p, st["id"])
    rec = read(rec_path, {})
    folder = p.path("stills")
    folder.mkdir(parents=True, exist_ok=True)
    if not force and rec.get("fingerprint") == fp and rec.get("content") and path(p, st["id"]).exists() \
            and render._content(path(p, st["id"])) == rec["content"]:
        render._log(f"{p.name} still {st['id']}: reusing the image")
        return rec
    for r in refs:
        if r["kind"] == "from":
            _frame(p, r)
    prompt = image_prompt(p, s, st, refs)
    write(folder / f"{st['id']}.prompt.txt", prompt)
    key = f"still-draws:{st['id']}"

    def submit():
        drawn = p.state().get(key) or {}
        n = drawn.get("n", 0) if drawn.get("fingerprint") == fp else 0
        if n >= MAX_DRAWS:
            raise ValueError(f"still {st['id']}: 同样的提示词和参考图已生成 {MAX_DRAWS} 次，未提交。别再重抽，换个做法：改 prompt"
                             "（换说法、写明不要什么）、先单独出一张道具图、少放几个人，或者不用参考照、改由动作表现。")
        uploaded = [render._upload(r["path"], "image-to-image") for r in refs]
        submitted = lumos.submit_nano_banana(prompt, uploaded, aspect_ratio=p.brief["aspect"], resolution=RESOLUTION,
                                             sample_count=1)
        p.remember(key, {"fingerprint": fp, "n": n + 1})          # paid generations, not resumed downloads
        return submitted

    # The new image and its board are made under staging names: until they are swapped in, the old record, board and
    # image (and whether it was accepted) stay as they were.
    staged = render._wait_download(p, f"still:{st['id']}", submit, folder / f"{st['id']}.new.png", fingerprint=fp,
                                   reroll=force)
    clues, boxes = hints(p, s, st, staged)
    board = _board(p, st, refs, staged, clues, boxes, folder / f"{st['id']}.board.new.jpg")
    write(rec_path, {})                             # stopped part way through the swap, nothing reads as current
    image = staged.replace(path(p, st["id"]))
    board = board.replace(folder / f"{st['id']}.board.jpg")
    rec = {"fingerprint": fp, "prompt": str(folder / f"{st['id']}.prompt.txt"), "refs": [str(r["path"]) for r in refs],
           "content": render._content(image), "hints": clues, "board": str(board), "ok": False}
    write(rec_path, rec)
    return rec


def generate(p: Project, only: list[str] | None = None, force: bool = False) -> dict:
    """Generate the selected stills at once. {still id: record or Exception}."""
    s = p.script()
    chosen, results = [], {}
    redrawn: set[str] = set()       # forced: the stills drawn again in this run and all built on them, at any depth
    for st in entries(s):
        again = [dep for dep in st.get("stills", []) if dep in redrawn]
        if again:
            redrawn.add(st["id"])
        if only and st["id"] not in only:
            continue
        try:
            _sources(p, s, st)
            if again:                           # it would be drawn over an image this run replaces
                raise NotReady(f"still {st['id']} builds on {', '.join(again)}, drawn again in this run (or built on "
                               f"one that is): check and accept the new ones first, then generate {st['id']}")
            chosen.append(st)
            if force:
                redrawn.add(st["id"])
        except NotReady as error:               # a still it builds on is not accepted, or its clip is not shot
            results[st["id"]] = error
            render._log(f"{p.name} still {st['id']}: not generated: {error}")
    with cf.ThreadPoolExecutor(max_workers=max(1, len(chosen))) as pool:
        results.update(render._gather({pool.submit(generate_one, p, s, st, force): st["id"] for st in chosen}))
    return results


def accept(p: Project, ids: list[str]) -> list[str]:
    """Record that each still's image was looked at and is good enough for its takes. Returns what to report."""
    s = p.script()
    stills = {st["id"]: st for st in entries(s)}
    unknown = [sid for sid in ids if sid not in stills]
    if unknown:
        raise ValueError(f"unknown stills {', '.join(unknown)} (script stills: {', '.join(stills) or 'none'})")
    out = []
    for sid in ids:
        rec = read(_record_path(p, sid), {})
        if not rec.get("content"):
            raise ValueError(f"still {sid}: nothing generated yet -- run stills {p.name} --ids {sid}")
        ready, why = status(p, s, stills[sid])
        if not ready and why != "generated, not checked yet":
            raise ValueError(f"still {sid}: {why} (stills {p.name} --ids {sid})")
        write(_record_path(p, sid), {**rec, "ok": True})
        shot = [x for x in stills[sid]["shots"] if p.path("clips", f"{x}.mp4").exists()]
        out.append(f"still {sid}: accepted; the takes of {', '.join(stills[sid]['shots'])} get it"
                   + (f" (already shot: {', '.join(shot)} -- reshoot them with clips --shots ... --force to use it)"
                      if shot else ""))
    return out
