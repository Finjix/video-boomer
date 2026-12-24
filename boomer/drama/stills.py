"""Reference images drawn by Nano Banana 3 (on Lumos) for every take, worked out from the script:

  prop-<id>            a prop of the script's `props` some shot uses and no asset shows: three views on a plain ground,
                       given to every image that names it and every shot that lists it, so it stays one and the same
                       thing across locations and takes (a variant in the other aspect keeps the image)
  diagram-<loc>        the location's staging diagram, from the marks of its `stage` (boomer.drama.stage): a plan and
                       a flat sketch, plain shapes and names; diagram-<loc>@<shot> after that shot's `stage` update,
                       drawn over the diagram before it
  plate-<loc>          the location's empty plate, from its `place` (no people)
  master-<loc>         the staging master: a wide frame from the main camera with the location's people in their places
                       (their character sheets, the plate and the staging diagram as references), for a
                       location with two or more shots with people
  master-<loc>@<shot>  the stage master after that shot's lasting `changes`, drawn over the master before it, so a
                       cut back to the wide shot shows the changed place instead of the opening layout
  key-<shot>           the shot's keyframe, from its `keyframe_prompt` (the sheets of its people, the plate and the
                       master of the moment it is in); the first shot of every take needs one

Each image is drawn once (one image per generation), then judged by the agent on its board (the image under its
references, with clues from the faces against the character sheets and drawn text) and accepted (`stills NAME --ok
ID`), edited (`--edit`: flaws changed, the rest kept; an edited image is never edited again) or drawn again, MAX_REDRAWS
times at most; then the best of its kept versions is picked (`pick NAME ID N`). An image that builds on another (a master on its plate, a keyframe on its master) waits until
that one is accepted, and a take is shot only once every image it gets is accepted and still matches the script.
The cover (a frame of the cut) is not generated.

  stills/<id>.png         the image the takes get        stills/<id>.board.jpg   the image beside its references
  stills/<id>.json        the record                     stills/<id>.prompt.txt  the prompt it was drawn from
  review/stills.jpg       every image side by side, to compare the look, light and props between them
"""
from __future__ import annotations

import concurrent.futures as cf
import os
import shutil
from pathlib import Path

from boomer.drama import media, render, stage, takes
from boomer.drama.project import Project, read, write

MODEL = "nano-banana-3"            # in the fingerprint: another model never reuses an old image
RESOLUTION = "2K"                  # about 2700x1500 at 16:9 (2720x1530 and 2752x1536 seen); the takes get a JPEG copy
MAX_REDRAWS = 4                    # redraws and edits of one image, whatever its prompt: then the best version is picked
MAX_EDITS = 1                      # edits on top of one drawn image: each redraws it all, harder and more plastic than before
MAX_CAST = 4                       # character sheets per image: Nano Banana keeps at most 4 people consistent
PHOTO = ("真实摄影的电影剧照，像用电影摄影机实拍的一帧：自然的皮肤质感和真实的材质细节，干净、不油腻，不过度锐化、不磨皮，"
         "没有塑料感、CG 感、噪点和脏污的色块。")
DIAGRAM = ("站位示意图（左半是俯视平面，右半是从主机位看过去的简图）：只说明每个人站在哪、朝哪边、门窗和主要道具在哪，"
           "左右以主机位为准；画面里不出现这张图的线条、色块、名字和文字")
DIAGRAM_LOOK = ("干净的平面示意图：浅米色底，纯色块和细线，简单图形，没有质感、光影、透视装饰和真实场景。图上的字只有下面写到的名字和"
                "“主机位”，用清楚的简体中文，每个名字写一次在左半、一次在右半，紧挨着它的图形，不互相遮挡；不写坐标、尺寸和别的说明。")
PROP_PHOTO = "真实摄影的道具照：自然的材质细节，干净，不过度锐化，没有塑料感、CG 感和噪点。"
MAX_PROPS = 6                      # prop images per drawn image (with 2 images, 4 sheets and the diagram: 13 of 14)
KINDS = {"prop": "道具图", "diagram": "站位图", "plate": "空镜", "master": "站位母版", "stage": "状态母版", "key": "关键帧"}


# ---------------------------------------------------------------- what is drawn, worked out from the script

def _shots_at(s: dict, location: str | None) -> list[dict]:
    return [x for x in s.get("shots", []) if location and x.get("location") == location]


def _place(s: dict, location: str | None) -> str:
    place = stage.location_of(s, location).get("place")
    return place.strip() if isinstance(place, str) else ""


def wants_master(s: dict, location: str | None) -> bool:
    """A location gets a staging master when it has a place and two or more shots with people (one has nothing to
    match)."""
    return bool(_place(s, location)) and sum(1 for x in _shots_at(s, location) if x.get("cast")) >= 2


def wants_stage(s: dict, shot: dict) -> bool:
    """A lasting change gets a stage master when its location has a staging master and a shot comes after it there."""
    if not shot.get("changes") or not wants_master(s, shot.get("location")):
        return False
    here = [x["id"] for x in _shots_at(s, shot["location"])]
    return here.index(shot["id"]) < len(here) - 1


def _masters(s: dict, location: str | None) -> list[dict]:
    """The location's masters in order, each {"id", "change" (the shot whose change it shows, None for the staging
    master), "shots" (staged from it: from the change on to the next one, that one included, since it starts in this
    state), "people" (who is there in this state), "after" (the stage-mark state it is in: the shot id after which
    those marks hold, "" for the opening)}. The opening master is left out when nobody is there at the opening: its
    shots get the plate, and the first stage master is drawn over the plate."""
    if not wants_master(s, location):
        return []
    known = {c["id"] for c in s.get("cast", [])}
    here = _shots_at(s, location)
    states = [{"id": f"master-{location}", "change": None, "shots": [], "after": ""}]
    for x in here:
        states[-1]["shots"].append(x)
        if wants_stage(s, x):
            after = next((y["id"] for y in reversed(here[:here.index(x) + 1]) if y.get("stage")), states[-1]["after"])
            states.append({"id": f"master-{location}@{x['id']}", "change": x, "shots": [], "after": after})
    out, before = [], []
    for k, st in enumerate(states):
        ending = st["shots"][-1] if k < len(states) - 1 else None    # its change ends this state
        seen = {w for x in here[:here.index(ending)] for w in x.get("cast", [])} if ending else set()
        marks = (stage._after(s, st["after"]) if st["after"] else stage.marks_at(s, None, location)) \
            if stage.has_stage(s, location) else []
        # The shot whose change ends this state still starts in it, but whoever comes in with that change is not
        # there yet: of its people only those seen here before count.
        people = list(dict.fromkeys([m["who"] for m in marks if m.get("who") in known]
                                    + [w for x in st["shots"] if x is not ending for w in x.get("cast", [])]
                                    + [w for w in (ending or {}).get("cast", []) if w in seen]))
        if not people and st["change"]:
            people = before                  # nobody seen in this state: whoever was there stays
        before = people
        if people or st["change"]:
            out.append({**st, "people": people})
    return out


def props_of(s: dict, shots: list[dict]) -> list[dict]:
    """The script's props these shots list, in the script's order."""
    listed = {i for x in shots for i in x.get("props", [])}
    return [x for x in s.get("props", []) if x["id"] in listed]


def prop_image(p: Project, prop: dict) -> Path:
    """The picture of a prop: its asset, else the drawn one."""
    return p.asset_path(prop["asset"]) if prop.get("asset") else path(p, f"prop-{prop['id']}")


def _named_props(s: dict, *texts) -> list[str]:
    """The ids of the used props these texts name (at most MAX_PROPS)."""
    text = " ".join(t for t in texts if isinstance(t, str))
    return [x["id"] for x in props_of(s, s.get("shots", [])) if x.get("name") and x["name"] in text][:MAX_PROPS]


def keyframe_needed(s: dict) -> list[str]:
    """Shots that must have a keyframe_prompt: the first shot of every take (it pins where the take starts)."""
    return [g["shots"][0]["id"] for g in render.clip_groups(s)]


def _diagram_id(location: str, after: str | None) -> str:
    return f"diagram-{location}@{after}" if after else f"diagram-{location}"


def entries(s: dict) -> list[dict]:
    """Every image to draw, each after the ones it builds on: {"id", "kind", "location", "shot" (the change or the
    keyframe's shot), "shots" (whose takes get it), "cast" (sheets drawn from, at most MAX_CAST), "named" (people in
    it with no sheet given: described in words), "props" (whose pictures it is given: those its own text names, for
    a keyframe of those its shot lists: one that only comes in later must not be in the opening frame), "deps", and for a
    diagram "after" (the stage state it shows: the shot id after which it holds, None for the opening)}. A plate is
    drawn only for a location some shot is at, a diagram only for a state some shot starts in."""
    own = {x["id"] for x in s.get("props", []) if not x.get("asset")}       # props drawn here, not given as an asset
    sheets = {c["id"] for c in s.get("cast", []) if c.get("asset")}

    def split(everyone: list[str]) -> tuple[list[str], list[str]]:
        """Sheets (at most MAX_CAST) and the rest, described in words."""
        drawn = [w for w in everyone if w in sheets][:MAX_CAST]
        return drawn, [w for w in everyone if w not in drawn]

    out, staged_from = [], {}
    for x in props_of(s, s.get("shots", [])):
        if x["id"] in own:
            out.append({"id": f"prop-{x['id']}", "kind": "prop", "location": None, "shot": None,
                        "shots": [y["id"] for y in s["shots"] if x["id"] in y.get("props", [])], "cast": [], "named": [],
                        "props": [], "deps": []})
    for loc in s.get("locations", []):
        lid = loc.get("id") if isinstance(loc, dict) else None
        here = _shots_at(s, lid)
        before = None                        # a diagram after a change is drawn over the one before it
        for _, after in [st for st in stage.states(s) if st[0] == lid]:
            starts = [x["id"] for x in here if stage.current(s, x) == after]
            if starts:
                sid = _diagram_id(lid, after)
                out.append({"id": sid, "kind": "diagram", "location": lid, "shot": after, "after": after,
                            "shots": starts, "cast": [], "named": [], "props": [], "deps": [before] if before else []})
                before = sid
        if not _place(s, lid) or not here:
            continue
        out.append({"id": f"plate-{lid}", "kind": "plate", "location": lid, "shot": None,
                    "shots": [x["id"] for x in here], "cast": [], "named": [], "props": _named_props(s, _place(s, lid)),
                    "deps": []})
        before = f"plate-{lid}"              # the image each master builds on
        for m in _masters(s, lid):
            drawn, named = split(m["people"])
            marks = [k.get("item") for k in ((stage._after(s, m["after"]) if m["after"] else stage.marks_at(s, None, lid))
                                             if stage.has_stage(s, lid) else [])]
            out.append({"id": m["id"], "kind": "stage" if m["change"] else "master", "location": lid,
                        "shot": m["change"]["id"] if m["change"] else None, "shots": [x["id"] for x in m["shots"]],
                        "cast": drawn, "named": named,
                        "deps": [before] + ([_diagram_id(lid, m["after"])] if stage.has_stage(s, lid) else []),
                        "props": _named_props(s, _place(s, lid), loc.get("blocking"), *marks,
                                              m["change"]["changes"] if m["change"] else None)})
            staged_from.update({x["id"]: m["id"] for x in m["shots"]})
            before = m["id"]
    known = {e["id"] for e in out}
    for x in s.get("shots", []):
        if not isinstance(x.get("keyframe_prompt"), str) or not x["keyframe_prompt"].strip():
            continue
        drawn, named = split(list(dict.fromkeys(x.get("cast", []))))
        deps = [d for d in (f"plate-{x.get('location')}", staged_from.get(x["id"])) if d in known]
        out.append({"id": f"key-{x['id']}", "kind": "key", "location": x.get("location"), "shot": x["id"],
                    "shots": [x["id"]], "cast": drawn, "named": named, "deps": deps,
                    "props": [i for i in _named_props(s, x["keyframe_prompt"], _place(s, x.get("location")), *_staging(s, x))
                              if i in x.get("props", [])]})
    for e in out:                       # after the image it builds on, which stays [图片1]
        e["deps"] = e["deps"] + [f"prop-{i}" for i in e["props"] if i in own]
    return out


def for_shots(s: dict, shots: list[dict]) -> list[dict]:
    """The images a take of `shots` is given, in the order of entries."""
    ids = {x["id"] for x in shots}
    return [e for e in entries(s) if ids.intersection(e["shots"])]


def problems(s: dict) -> list[str]:
    """Input errors: the first shot of a take with no keyframe_prompt (creative.check says one that is not text)."""
    errors = []
    by_id = {x["id"]: x for x in s.get("shots", [])}
    for sid in keyframe_needed(s):          # creative.check calls it once the clip groups are sound
        if not str(by_id[sid].get("keyframe_prompt") or "").strip():
            errors.append(f"{sid}: the first shot of a take needs a keyframe_prompt (its opening frame in words: "
                              "size and angle, who is where doing what, the expression, what is behind them)")
    return errors


def path(p: Project, sid: str) -> Path:
    return p.path("stills", f"{sid}.png")


def _record_path(p: Project, sid: str) -> Path:
    return p.path("stills", f"{sid}.json")


# ---------------------------------------------------------------- what an image is drawn from

class NotReady(ValueError):
    """An image cannot be drawn yet: one it builds on is not accepted."""


def _sources(p: Project, s: dict, e: dict) -> list[dict]:
    """The image's references in order: {"path", "kind", "part" (what the fingerprint holds), "label", "text"}."""
    names = render._who(s)
    cast = {c["id"]: c for c in s.get("cast", [])}
    by_id = {x["id"]: x for x in entries(s)}
    out, diagram = [], None
    for dep in e["deps"]:
        ready, why = status(p, s, by_id[dep])
        if not ready:
            why = "it waits for an image it builds on" if why.startswith("waits for") else why
            raise NotReady(f"waits for {dep} to be accepted ({dep}: {why})")
        if by_id[dep]["kind"] == "prop":
            continue                    # given with the props below
        if by_id[dep]["kind"] == "diagram":
            diagram = {"path": path(p, dep), "kind": "diagram", "part": render._content(path(p, dep)),
                       "label": f"{KINDS['diagram']} {dep}",
                       "text": "这个地点在这次变化之前的站位示意图：版式、场地、颜色和没变的标记都照这张" if e["kind"] == "diagram" else DIAGRAM}
            continue                    # given last
        what = {"plate": "这个地点的空镜：场地、陈设、光线和色调都照这张",
                "master": "这个地点的站位母版：场地、光线、色调，每个人站在哪、朝哪边、谁高谁矮，门窗和主要道具在哪都照这张",
                "stage": "这个地点现在的状态母版（之前的持久变化都已经发生）：场地、光线、色调，人物和道具的位置都照这张"}
        text = what[by_id[dep]["kind"]]
        if e["kind"] == "key":          # a wide view from the main camera: the keyframe frames its own shot
            text += "；它是从主机位看的大全景，这一镜按下面写的景别和机位重新取景，不照搬它的构图"
        if e["kind"] == "stage" and by_id[dep]["kind"] != "plate":
            text = ("这个地点在这次变化之前的样子：机位、构图、场地、光线、色调、人物和道具都照这张，只改下面写的变化")
        out.append({"path": path(p, dep), "kind": by_id[dep]["kind"], "part": render._content(path(p, dep)),
                    "label": f"{KINDS[by_id[dep]['kind']]} {dep}", "text": text})
    for who in e["cast"]:
        c = cast[who]
        sheet = p.asset_path(c["asset"])
        out.append({"path": sheet, "kind": "sheet", "part": render._content(sheet), "label": f"{c.get('name') or who}定妆照",
                    "names": [c.get("name"), c.get("look_zh")],
                    "text": f"{names[who]}（{c.get('name') or who}）的定妆照：脸、发型、体型和衣着照这张；定妆照里的排版、"
                            "文字说明、表情小图和手上拿的东西不要画进来"})
    for x in s.get("props", []):
        if x["id"] in e["props"]:
            image = prop_image(p, x)
            out.append({"path": image, "kind": "prop", "part": render._content(image), "label": f"{x['name']}道具图",
                        "names": [x["name"]],
                        "text": f"道具「{x['name']}」的样子：画面里有它时，样式、颜色、材质和新旧照这张，是同一件；"
                                + (f"真实大小：{x['size'].strip().rstrip('。')}，近景里也按这个大小画，不缩小；" if x.get("size")
                                   else "大小、")
                                + "位置和角度按下面写的来，不照搬这张图的背景和排列，下面没写到就不画"})
    return out + ([diagram] if diagram else [])


def _staging(s: dict, shot: dict) -> list[str]:
    """What a keyframe keeps from the shots before it: the fixed or opening staging, the lasting changes so far and
    how the previous shot there ended."""
    loc = stage.location_of(s, shot.get("location"))
    changed = stage.changes_before(s, shot)
    out = []
    if loc.get("blocking") and shot.get("cast"):
        out.append(f"{'开场站位' if changed else '固定站位'}（左右以主机位为准，反打只换机位不换人的位置）：{loc['blocking']}")
    if changed:
        out.append("这里已经发生、一直保持的变化：" + "".join(f"{sid}之后{text.rstrip('。')}。" for sid, text in changed))
    here = _shots_at(s, shot.get("location"))
    k = next((k for k, x in enumerate(here) if x["id"] == shot["id"]), 0)
    if k and here[k - 1].get("end_state"):
        out.append(f"上一个镜头结束时：{here[k - 1]['end_state']}（手里的东西、衣着和发生过的事接着保持）")
    behind = shot.get("background") or loc.get("background_motion")
    if behind:
        out.append(f"背景（一直是这个地点，不换地方）：{behind}")
    return out


def _aspect(p: Project, e: dict) -> str:
    """A prop's picture and a diagram (two panels side by side) are wide in both aspects of a film; every other image
    is framed for this one."""
    return "16:9" if e["kind"] in ("prop", "diagram") else p.brief["aspect"]


def _prop_prompt(prop: dict) -> str:
    return "\n".join([PROP_PHOTO,
                      f"道具「{prop['name']}」的参考图：同一件东西的三个角度（正面、侧面、斜后方）从左到右并排，大小一样，整件都拍全，"
                      "浅灰色纯色背景，光线均匀。只有这一件东西，没有人和手，没有别的东西，不加说明文字和标注。",
                      f"样子：{prop['look_zh'].strip()}",
                      f"横构图（16:9）。{render.NO_TEXT}"])


def _diagram_prompt(s: dict, e: dict, refs: list[dict]) -> str:
    lines = ["画一张横构图（16:9）的站位示意图，给摄影组看每个人和每件东西在哪。中间一条竖线把画面分成一样大的左右两半，两半画的是同一个场面。",
             "左半是俯视平面图：一个按场地宽深比例画的矩形，上边是后墙，下边靠镜头，下边外面正中画一个小摄影机，写“主机位”，镜头朝上。"
             "人画成纯色圆点，用一个黑色箭头指出面朝哪边；物件画成方块，左右的边长是宽，上下的边长是深，宽大于深的画成横的。",
             "右半是从主机位平视看过去的简图：地面和后墙各一个色块，身体是纯色的简单人形，头是肤色的圆，近大远小，姿势看得出来；"
             "朝向靠头来认：朝镜头画两只眼睛，朝一侧只画那一侧的一只眼睛，背对镜头把整个头涂成深棕色；"
             "物件画成方块，高矮按尺寸和人比。左右次序和左半完全一致。",
             DIAGRAM_LOOK]
    if refs:
        lines.append("；".join(f"[图片{n}]是{r['text']}" for n, r in enumerate(refs, 1))
                     + f"。只改这次的变化：{stage.updated(s, e['after'])}。")
    lines += stage.describe(s, e["location"], e["after"])
    lines.append("只画上面列出的人和物件，一个不多，一个不少，每个在左右两半各出现一次。")
    return "\n".join(lines)


def image_prompt(p: Project, s: dict, e: dict, refs: list[dict]) -> str:
    if e["kind"] == "prop":
        return _prop_prompt(next(x for x in s["props"] if f"prop-{x['id']}" == e["id"]))
    if e["kind"] == "diagram":
        return _diagram_prompt(s, e, refs)
    aspect = p.brief["aspect"]
    names = render._who(s)
    loc = stage.location_of(s, e["location"])
    shot = next((x for x in s.get("shots", []) if x["id"] == e["shot"]), None)
    lines = [PHOTO]
    if refs:
        lines.append("；".join(f"[图片{n}]是{r['text']}" for n, r in enumerate(refs, 1)) + "。")
    everyone = "、".join(names.get(w, w) for w in e["cast"] + e["named"])
    if e["kind"] == "plate":
        lines.append("这个地点的定场空镜：从主机位看过去的大全景，看得到整个场地，画面里没有人。")
    elif e["kind"] == "master":
        lines.append(f"这个地点的站位母版：从主机位拍的大全景，看得到整个场地和这里的每个人（{everyone}），各自在固定的位置上，"
                     "姿势清楚，被道具挡住也看得出在做什么。后面这里的每个镜头都照这张的人物位置、朝向、高矮和门窗道具位置，"
                     "所以只画这些人，不多画别人。人手里只拿这里写到的东西，定妆照里的工具和道具不带。")
    elif e["kind"] == "stage":
        lines.append(f"这个地点的状态母版：和[图片1]同一个大全景，画出镜头{e['shot']}造成的持久变化，变化已经完成：{shot['changes']}")
        empty = e["deps"][0].startswith("plate-")          # nobody at the opening: drawn over the plate
        lines.append("变化没写到的都和[图片1]一样：墙、家具和道具在原处" + ("。" if empty else "，每个人的位置、朝向和姿势不变。")
                     + "后面这里的镜头都照这张的状态，所以变化要看得清楚。"
                     f"画面里的人：{everyone or '没有人'}，不多画别人；人手里只拿这里写到的东西，定妆照里的工具和道具不带。")
    if e["kind"] != "key" and _place(s, e["location"]):
        lines.append(f"地点：{_place(s, e['location'])}")
    if (e["kind"] == "master" or e["kind"] == "stage" and e["deps"][0].startswith("plate-") and everyone) \
            and loc.get("blocking"):
        lines.append(f"站位（左右以这个主机位为准）：{loc['blocking']}")
    if e["kind"] == "key":
        if _place(s, e["location"]):
            lines.append(f"地点：{_place(s, e['location'])}")
        lines += _staging(s, shot)
        lines.append(f"镜头（{shot.get('shot', '')}）：{shot['keyframe_prompt'].strip()}")
        lines.append("这是一个真人电影镜头的第一帧" + ("，每个人已经在表演：眉眼、嘴和手都带着情绪，不是摆拍的平静脸。"
                                                     if shot.get("cast") else "。") + render.in_frame(s, shot))
    for who in e["named"]:
        c = next((c for c in s.get("cast", []) if c["id"] == who), {})
        lines.append(f"{names.get(who, who)}没有给定妆照，照文字画：{c.get('look_zh') or c.get('name') or who}。")
    if s.get("style"):
        lines.append(f"画面风格：{s['style']}")
    lines.append(f"{'横' if aspect == '16:9' else '竖'}构图（{aspect}）。{render.SCALE}{render.NO_TEXT}"
                 + (render.VERTICAL_SAFE if aspect == "9:16" else ""))     # the takes copy the image's composition
    return "\n".join(lines)


def edit_prompt(e: dict, change: str, refs: list[dict]) -> str:
    """The prompt of a local edit; `refs` starts with the image being edited."""
    lines = ["[图片1]是要修改的原图。只改下面写的地方，其余都和[图片1]一样：机位、构图、场地，每个人的位置、姿势、脸和衣着，"
             "道具、光线和色调都不变，不重新取景，不添加别的东西。",
             f"修改：{change.strip()}"]
    if refs[1:]:
        lines.append("；".join(f"[图片{n}]是{r['text']}" for n, r in enumerate(refs[1:], 2)) + "。这些图只用来画对要改的地方。")
    if e["kind"] == "diagram":              # its names are meant to be there
        return "\n".join(lines + [DIAGRAM_LOOK.replace("下面写到的", "[图片1]里和修改里写到的")])
    lines.append((PROP_PHOTO if e["kind"] == "prop" else PHOTO) + render.NO_TEXT)
    return "\n".join(lines)


def fingerprint(p: Project, s: dict, e: dict, refs: list[dict] | None = None) -> str:
    refs = _sources(p, s, e) if refs is None else refs
    return render._fingerprint(MODEL, RESOLUTION, _aspect(p, e), image_prompt(p, s, e, refs),
                               *(r["part"] for r in refs))


def status(p: Project, s: dict, e: dict) -> tuple[bool, str]:
    """(ready, why not): an image is ready once the image of the current script and references was looked at and
    accepted (`stills NAME --ok ID`), and stills/<id>.png is still that image."""
    rec = read(_record_path(p, e["id"]), {})
    try:
        current = fingerprint(p, s, e)
    except NotReady as error:
        return False, str(error)
    if not rec.get("content"):
        return False, "not generated yet"
    if rec.get("fingerprint") != current:
        return False, "the script or a reference image changed since it was generated: generate it again"
    if not path(p, e["id"]).exists() or render._content(path(p, e["id"])) != rec["content"]:
        return False, "the image changed after it was generated: generate it again"
    if not rec.get("ok"):
        return False, "generated, not checked yet"
    return True, "checked and accepted"


# ---------------------------------------------------------------- generating, checking, accepting

def snapshot(image: Path, dst: Path) -> Path:
    """A take's own JPEG copy of an image it is given (what it was shot from, after later redraws too)."""
    from PIL import Image
    dst.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(image) as im:
        im.convert("RGB").save(dst, "JPEG", quality=92)
    return dst


def _scaled(image):
    """A copy with its short side at 720 px, the frame size the detectors' thresholds are set for."""
    import cv2
    h, w = image.shape[:2]
    k = 720 / min(h, w)
    return image if abs(k - 1) < 0.01 else cv2.resize(image, (round(w * k), round(h * k)), interpolation=cv2.INTER_AREA)


def hints(p: Project, s: dict, e: dict, image: Path) -> tuple[list[str], list[list[int]]]:
    """Clues on a generated image, and boxes to draw on the board (720p coordinates): a person drawn from a sheet
    whose face is not found, faces like nobody on the sheets (a plate should have none), text in the picture and text
    on or behind people (costume prints from the sheets included). Only clues: the image itself is what is judged."""
    if e["kind"] == "diagram":              # drawn shapes with names: no faces to know, and the text belongs there
        return ["对着脚本 stage 的坐标逐个看：人和东西齐不齐、有没有多，左右远近、朝向和名字对不对，左右两半是否一致"], []
    if os.environ.get("VIDEO_BOOMER_VISION", "1") == "0":
        return ["人脸和文字检测已关（VIDEO_BOOMER_VISION=0）：认人和找字全靠眼睛看"], []
    from boomer.drama import faces, glyphs
    names = render._who(s)
    cast = {c["id"]: c for c in s.get("cast", [])}
    out, boxes = [], []
    try:
        image = _scaled(faces.read_image(image))
        sheets = {who: p.asset_path(cast[who]["asset"]) for who in e["cast"]}
        own, prints = faces.gallery(sheets)
        found = faces.scan([(0.0, image)], own, prints)
        for who in e["cast"]:
            best = max((f["sim"] for f in found if f["near"] == who), default=None)
            if not any(f["who"] == who for f in found):
                out.append(f"没认出{names[who]}的脸" + (f"（最像 {best:.2f}）" if best is not None else "（没找到像的脸）")
                           + "：对照定妆照看是不是本人（背对或被挡住的不算）")
        strangers = [f for f in found if f["who"] is None and not f["print"] and f["sim"] < faces.STRANGER]
        if strangers:
            out.append(f"{len(strangers)} 张脸不像任何定妆照：看是不是多出来的人" if e["cast"] or e["named"] else
                       f"画面里有 {len(strangers)} 张脸：这张不该有人")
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


def _board(p: Project, e: dict, refs: list[dict], image: Path, clues: list[str], boxes: list, out: Path) -> Path:
    """Every reference (wrapped onto as many rows as they need) over the image, with its clues and boxes. For layout,
    size, people and text; texture is judged on the full-size image."""
    from PIL import Image, ImageDraw, ImageFont
    font = ImageFont.truetype(str(stage.FONT), 26)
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
    head = f"{e['id']}（{KINDS[e['kind']]}）的参考：" + "、".join(label for _, label in thumbs)
    head = [head[i:i + 52] for i in range(0, len(head), 52)]
    with Image.open(image) as im:
        im = im.convert("RGB")
    k = min(width / im.width, 1100 / im.height)                  # a vertical image stays on one screen
    big = im.resize((round(im.width * k), round(im.height * k)))
    draw = ImageDraw.Draw(big)
    scale = big.width / (720 * im.width / min(im.width, im.height))
    for x, y, w, h in boxes:
        draw.rectangle([x * scale, y * scale, (x + w) * scale, (y + h) * scale], outline="#ff3030", width=4)
    label = f"{KINDS[e['kind']]}：" + ("；".join(clues) or "没有自动提示")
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


def _replace(src: Path, dst: Path) -> Path:
    """src.replace(dst), retried while Windows briefly refuses it (another process reading dst), as project.write."""
    import time
    for attempt in range(20):
        try:
            return src.replace(dst)
        except PermissionError:
            if attempt == 19:
                raise
            time.sleep(0.25)


def versions(p: Project, sid: str) -> dict[int, Path]:
    """{N: the kept image}, oldest first (stills/versions/<id>/v<N>/, with its record, prompt and board)."""
    found = p.path("stills", "versions", sid).glob(f"v*/{sid}.png")
    return dict(sorted((int(f.parent.name[1:]), f) for f in found if f.parent.name[1:].isdigit()))


def keep(p: Project, sid: str) -> int | None:
    """Keep the current image as a version (once per content). Returns its number, None without an image."""
    image = path(p, sid)
    if not image.exists():
        return None
    content, kept = render._content(image), versions(p, sid)
    for n, f in kept.items():
        if render._content(f) == content:
            return n
    n = max(kept, default=0) + 1
    folder = p.path("stills", "versions", sid, f"v{n}")
    folder.mkdir(parents=True, exist_ok=True)
    rec = read(_record_path(p, sid), {})
    if rec.get("content") == content:       # else changed by hand: its record, prompt and board are not this image's
        write(folder / f"{sid}.json", rec)
        for name in (f"{sid}.prompt.txt", f"{sid}.board.jpg"):
            if p.path("stills", name).exists():
                shutil.copy2(p.path("stills", name), folder / name)
    tmp = folder / "image.tmp"              # the image last: a version without one was never finished
    shutil.copy2(image, tmp)
    _replace(tmp, folder / image.name)
    return n


def pick(p: Project, sid: str, n: int) -> None:
    """Use version `n`, looked at and chosen as the best, for the script as it is now: put back and accepted."""
    s = p.script()
    e = next(e for e in entries(s) if e["id"] == sid)
    fp = fingerprint(p, s, e)               # NotReady while an image it builds on is not accepted
    keep(p, sid)
    kept = versions(p, sid)
    if n not in kept:
        raise ValueError(f"{sid}: no version {n} (kept: {', '.join(map(str, kept)) or 'none'})")
    folder = kept[n].parent
    rec = read(folder / f"{sid}.json", {})
    write(_record_path(p, sid), {})         # stopped part way through the swap, nothing reads as current
    for name in (f"{sid}.prompt.txt", f"{sid}.board.jpg"):
        p.path("stills", name).unlink(missing_ok=True)
        if (folder / name).exists():
            shutil.copy2(folder / name, p.path("stills", name))
    tmp = p.path("stills", f"{sid}.pick.png")
    shutil.copy2(kept[n], tmp)
    image = _replace(tmp, path(p, sid))
    write(_record_path(p, sid), {"hints": [], "board": str(p.path("stills", f"{sid}.board.jpg")), **rec,
                                 "fingerprint": fp, "content": render._content(image), "ok": True})
    try:
        contact_sheet(p, s)
    except OSError as error:                # the pick stands; only the side-by-side sheet is stale
        render._log(f"{p.name}: review/stills.jpg not updated ({error})")


def generate_one(p: Project, s: dict, e: dict, force: bool = False, change: str | None = None) -> dict:
    """Generate (or reuse) one image, or make the local edit `change` to the current one; check it and draw its board.
    Returns the record."""
    from lumos_api import lumos
    refs = _sources(p, s, e)
    fp = fingerprint(p, s, e, refs)
    rec_path = _record_path(p, e["id"])
    rec = read(rec_path, {})
    folder = p.path("stills")
    folder.mkdir(parents=True, exist_ok=True)
    if not force and not change and rec.get("fingerprint") == fp and rec.get("content") and path(p, e["id"]).exists() \
            and render._content(path(p, e["id"])) == rec["content"]:
        render._log(f"{p.name} {e['id']}: reusing the image")
        return rec
    built_on = {dep: render._content(path(p, dep)) for dep in e["deps"]}
    job_fp = fp
    if change:
        n = keep(p, e["id"])
        if n is None:
            raise ValueError(f"{e['id']}: 还没有图，没法局部编辑：先 stills {p.name} --ids {e['id']} 画一张")
        source = versions(p, e["id"])[n]        # the kept copy: the current image is replaced by the edit
        if len(read(source.with_suffix(".json"), {}).get("edits", [])) >= MAX_EDITS:
            raise ValueError(f"{e['id']} 这张图已经局部编辑过 {MAX_EDITS} 次，未提交：在改过的图上再改，质感会越来越油腻。"
                             f"把要改的都写进脚本里它来自的文字，再用 stills {p.name} --ids {e['id']} --force 重画；"
                             f"或用 pick {p.name} {e['id']} 换回没改过的一版，把要改的一次写全。")
        refs = [{"path": source, "part": render._content(source), "label": f"修改前 v{n}"}] \
            + [r for r in refs if any(name and name in change for name in r.get("names", []))]
        prompt = edit_prompt(e, change, refs)
        job_fp = render._fingerprint(MODEL, RESOLUTION, _aspect(p, e), prompt, *(r["part"] for r in refs))
    else:
        prompt = image_prompt(p, s, e, refs)
    key = f"still-draws:{e['id']}"

    def drawn() -> dict:
        """The images drawn so far, counted afresh once an image this one builds on was replaced (that is no fault
        of this one); a changed prompt goes on counting."""
        state = p.state().get(key) or {}
        before = state.get("deps", {})
        fresh = any(before.get(dep, content) != content for dep, content in built_on.items())
        return {"deps": {**before, **built_on}, "n": 0 if fresh else state.get("n", 0), "jobs": state.get("jobs", [])}

    def submit():
        if drawn()["n"] > MAX_REDRAWS:          # the first image and its redraws
            raise ValueError(f"{e['id']} 已返工 {MAX_REDRAWS} 次，达到上限，未提交。用 pick {p.name} {e['id']} 列出各版，"
                             f"对比后用 pick {p.name} {e['id']} <版本> 选最好的一版。")
        uploaded = [render._upload(r["path"], "image-to-image") for r in refs]
        return lumos.submit_nano_banana(prompt, uploaded, aspect_ratio=_aspect(p, e), resolution=RESOLUTION,
                                        sample_count=1)

    # The new image and its board are made under staging names: until they are swapped in, the old record, board and
    # image (and whether it was accepted) stay as they were.
    staged = render._wait_download(p, f"still:{e['id']}", submit, folder / f"{e['id']}.new.png", fingerprint=job_fp,
                                   reroll=force or bool(change))
    job = (p.state().get(f"still:{e['id']}") or {}).get("generation_id")
    count = drawn()                          # images that came back, not submissions the server failed
    if job not in count["jobs"]:
        p.remember(key, {**count, "n": count["n"] + 1, "jobs": (count["jobs"] + [job])[-MAX_REDRAWS - 1:]})
    clues, boxes = hints(p, s, e, staged)
    board = _board(p, e, refs, staged, clues, boxes, folder / f"{e['id']}.board.new.jpg")
    keep(p, e["id"])                                # the image it replaces
    write(rec_path, {})                             # stopped part way through the swap, nothing reads as current
    image = _replace(staged, path(p, e["id"]))
    board = _replace(board, folder / f"{e['id']}.board.jpg")
    write(folder / f"{e['id']}.prompt.txt", prompt)
    edits = [change] if change else []
    rec = {"fingerprint": fp, "edits": edits, "prompt": str(folder / f"{e['id']}.prompt.txt"), "refs": [str(r["path"]) for r in refs],
           "content": render._content(image), "hints": clues, "board": str(board), "ok": False}
    write(rec_path, rec)
    return rec


def generate(p: Project, only: list[str] | None = None, force: bool = False) -> dict:
    """Generate every selected image that can be drawn now (what it builds on is accepted), all at once; then the
    side-by-side sheet. {image id: record or Exception (NotReady for one still waiting)}."""
    s = p.script()
    chosen, results = [], {}
    redrawn: set[str] = set()       # forced: the images drawn again in this run and all built on them, at any depth
    for e in entries(s):
        again = [dep for dep in e["deps"] if dep in redrawn]
        if again:
            redrawn.add(e["id"])
        if only and e["id"] not in only:
            continue
        try:
            _sources(p, s, e)
            if again:                           # it would be drawn over an image this run replaces
                raise NotReady(f"waits for {', '.join(again)}, drawn again in this run (or built on one that is): "
                               f"check and accept the new ones first, then generate {e['id']}")
            chosen.append(e)
            if force:
                redrawn.add(e["id"])
        except NotReady as error:               # an image it builds on is not accepted yet
            results[e["id"]] = error
    with cf.ThreadPoolExecutor(max_workers=max(1, len(chosen))) as pool:
        results.update(render._gather({pool.submit(generate_one, p, s, e, force): e["id"] for e in chosen}))
    try:
        contact_sheet(p, s)
    except OSError as error:                # what was drawn is still reported
        render._log(f"{p.name}: review/stills.jpg not updated ({error})")
    return results


def edit(p: Project, sid: str, change: str) -> dict:
    """Make one local edit to an image. {sid: record or Exception}, as generate."""
    s = p.script()
    e = next(e for e in entries(s) if e["id"] == sid)
    with cf.ThreadPoolExecutor(max_workers=1) as pool:
        results = render._gather({pool.submit(generate_one, p, s, e, change=change): sid})
    try:
        contact_sheet(p, s)
    except OSError as error:                # what was drawn is still reported
        render._log(f"{p.name}: review/stills.jpg not updated ({error})")
    return results


def contact_sheet(p: Project, s: dict | None = None) -> Path | None:
    """Every image there is side by side with its id and state (review/stills.jpg): plates, masters and keyframes
    of one film should share one look, light and props."""
    s = p.script() if s is None else s
    have = [(e, path(p, e["id"])) for e in entries(s) if path(p, e["id"]).exists()]
    if not have:
        return None
    labels = [f"{e['id']}{'' if status(p, s, e)[0] else ' (not accepted)'}" for e, _ in have]
    return media.image_grid([f for _, f in have], p.path("review", "stills.jpg"), columns=4, width=480, labels=labels)


def copy_props(src: Project, dst: Project) -> list[str]:
    """Give a variant the source film's prop pictures (accepted ones stay accepted): the same things, not redrawn."""
    out = []
    for rec_path in sorted(src.path("stills").glob("prop-*.json")):
        rec, sid = read(rec_path, {}), rec_path.stem
        if not rec.get("content") or not path(src, sid).exists():
            continue
        dst.path("stills").mkdir(parents=True, exist_ok=True)
        for name in (f"{sid}.png", f"{sid}.prompt.txt", f"{sid}.board.jpg"):
            if src.path("stills", name).exists():
                shutil.copy2(src.path("stills", name), dst.path("stills", name))
        write(_record_path(dst, sid), {**rec, "prompt": str(dst.path("stills", f"{sid}.prompt.txt")),
                                       "board": str(dst.path("stills", f"{sid}.board.jpg"))})
        out.append(sid)
    return out


def _shot_without(p: Project, sid: str, shot: str) -> bool:
    """Whether shot `shot` has a clip whose take was not given the current stills/<sid>.png."""
    if not p.path("clips", f"{shot}.mp4").exists():
        return False
    return read(takes.refs_path(p, shot), {}).get("stills", {}).get(sid) != render._content(path(p, sid))


def accept(p: Project, ids: list[str]) -> list[str]:
    """Record that each image was looked at and is good enough for its takes (all or none of them). Returns what to
    report."""
    s = p.script()
    known = {e["id"]: e for e in entries(s)}
    unknown = [sid for sid in ids if sid not in known]
    if unknown:
        raise ValueError(f"unknown images {', '.join(unknown)} (this script's: {', '.join(known) or 'none'})")
    bad = []
    for sid in dict.fromkeys(ids):
        ready, why = status(p, s, known[sid])
        if not read(_record_path(p, sid), {}).get("content") and not why.startswith("waits for"):
            bad.append(f"{sid}: nothing generated yet -- run stills {p.name} --ids {sid}")
        elif not ready and why != "generated, not checked yet":
            bad.append(f"{sid}: {why}" + ("" if why.startswith("waits for") else f" (stills {p.name} --ids {sid})"))
    if bad:
        raise ValueError("nothing accepted: " + "; ".join(bad))
    out = []
    for sid in dict.fromkeys(ids):
        write(_record_path(p, sid), {**read(_record_path(p, sid), {}), "ok": True})
        shot = [x for x in known[sid]["shots"] if _shot_without(p, sid, x)]
        later = [e["id"] for e in known.values() if sid in e["deps"]]
        out.append(f"{sid}: accepted" + (f"; the takes of {', '.join(known[sid]['shots'])} get it"
                                         if known[sid]["shots"] else "")
                   + (f"; {', '.join(later)} build on it" if later else "")
                   + (f" (already shot without it: {', '.join(shot)} -- reshoot them with clips --shots ... --force "
                      "to use it)" if shot else ""))
    try:
        contact_sheet(p, s)
    except OSError as error:                # the acceptances stand; only the side-by-side sheet is stale
        out.append(f"review/stills.jpg not updated ({error})")
    return out
