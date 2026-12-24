"""The staging of each location: where people, doors and props are, and how the shots change it.

A location's `stage` lists marks on its floor, seen from the main camera: x from 0 (left) to 1 (right), z from 0
(near the camera) to 1 (the back wall). A shot's own `stage` moves, adds or removes marks from that shot on (a lasting
change). Each state has a staging diagram for the video model, drawn by Nano Banana 3 from the state in words
(`describe`) like the other reference images (boomer.drama.stills): a plan from above on the left and a flat sketch
from the main camera on the right, plain shapes and names only, so the picture borrows the positions and no look.
"""
from __future__ import annotations

from boomer.drama.project import ASSETS

FONT = ASSETS / "fonts" / "source-han-sans-sc" / "SourceHanSansSC-Heavy.otf"
PEOPLE_COLORS = ["红色", "蓝色", "黄色", "绿色", "紫色", "橙色", "青色", "玫红色"]
FACINGS = ("镜头", "后", "左", "右")
MARK_KEYS = {"who", "item", "x", "z", "facing", "pose", "w", "d", "h", "y", "gone"}
STAGE_KEYS = {"location": {"width", "depth", "marks"}, "shot": {"marks"}}


def _stage(x: dict) -> dict:
    st = x.get("stage") if isinstance(x, dict) else None
    return st if isinstance(st, dict) else {}


def _marks(x: dict) -> list[dict]:
    marks = _stage(x).get("marks")
    return [m for m in marks if isinstance(m, dict)] if isinstance(marks, list) else []


def marks_at(s: dict, shot: dict | None, location: str | None = None) -> list[dict]:
    """The location's marks as they stand when `shot` starts (its own update not applied); shot None = the opening."""
    loc = location_of(s, shot["location"] if shot else location)
    marks = [dict(m) for m in _marks(loc)]
    if shot is None:
        return marks
    for x in s.get("shots", []):
        if x["id"] == shot["id"]:
            break
        if x.get("location") == loc.get("id") and _stage(x):
            marks = apply(marks, _marks(x))
    return marks


def apply(marks: list[dict], updates: list[dict]) -> list[dict]:
    """Update marks by name: changed fields merge, `gone` removes, a new name is added."""
    out = [dict(m) for m in marks]
    for u in updates:
        k = next((i for i, m in enumerate(out) if _name(m) == _name(u)), None)
        if u.get("gone"):
            if k is not None:
                out.pop(k)
        elif k is None:
            out.append(dict(u))
        else:
            out[k].update(u)
    return out


def _name(m: dict) -> str:
    return m.get("who") or m.get("item") or ""


def location_of(s: dict, location: str | None) -> dict:
    return next((l for l in s.get("locations", []) if isinstance(l, dict) and l.get("id") == location), {})


def has_stage(s: dict, location: str | None) -> bool:
    return bool(_marks(location_of(s, location)))


def states(s: dict) -> list[tuple[str, str | None]]:
    """(location, shot id after which the state holds; None = opening) for every state."""
    out = []
    for loc in s.get("locations", []):
        if has_stage(s, loc["id"]):
            out.append((loc["id"], None))
            out += [(loc["id"], x["id"]) for x in s.get("shots", []) if x.get("location") == loc["id"] and _stage(x)]
    return out


def current(s: dict, shot: dict) -> str | None:
    """The shot id of the last update before `shot` at its location (None = the opening state)."""
    last = None
    for x in s.get("shots", []):
        if x["id"] == shot["id"]:
            return last
        if x.get("location") == shot.get("location") and _stage(x):
            last = x["id"]
    return last


def problems(s: dict) -> list[str]:
    """Input errors in the stages and their marks. A location's own marks each need x and z. A shot's update moves
    or changes marks on the stage at that point, removes them (`gone`) or adds one, which needs x and z (a name not
    there at that point, or one back after `gone`). A facing that names a mark names one on the stage in that state."""
    cast = {c["id"] for c in s.get("cast", []) if isinstance(c, dict)}
    shots = [x for x in s.get("shots", []) if isinstance(x, dict)]
    out = []

    def check(where: str, value, kind: str, before: set | None) -> list[dict]:
        """Report one stage's errors (`before`: the names on the stage before a shot's update; None for a location's
        own marks) and return the marks that can be applied."""
        if not isinstance(value, dict):
            out.append(f"{where}: stage must be an object with marks")
            return []
        unknown = set(value) - STAGE_KEYS[kind]
        if unknown:
            out.append(f"{where}: stage has unknown fields {sorted(unknown)}")
        for key in ("width", "depth"):
            if key in value and not (isinstance(value[key], (int, float)) and not isinstance(value[key], bool)
                                     and 0 < value[key] <= 100):
                out.append(f"{where}: stage {key} must be metres (a number above 0, up to 100)")
        marks = value.get("marks")
        if not isinstance(marks, list) or (kind == "location" and not marks):
            out.append(f"{where}: stage.marks must be a list" + (" of marks" if kind == "location" else ""))
            return []
        good = []
        for m in marks:
            if not isinstance(m, dict) or bool(m.get("who")) == bool(m.get("item")):
                out.append(f"{where}: each stage mark names exactly one of who (a cast id) or item")
                continue
            name = _name(m)
            bad = [k for k in ("who", "item", "facing", "pose") if k in m and not isinstance(m[k], str)]
            out.extend(f"{where}: stage mark {name if isinstance(name, str) else repr(name)} {k} must be text"
                       for k in bad)
            if not isinstance(name, str):
                continue
            unknown = set(m) - MARK_KEYS
            if unknown:
                out.append(f"{where}: stage mark {name} has unknown fields {sorted(unknown)}")
            if m.get("who") and m["who"] not in cast:
                out.append(f"{where}: stage mark who={m['who']!r} is not in cast")
            for key in ("x", "z", "w", "d"):
                if key in m and not (isinstance(m[key], (int, float)) and 0 <= m[key] <= 1):
                    out.append(f"{where}: stage mark {name} {key} must be 0-1")
            for key in ("h", "y"):
                if key in m and not (isinstance(m[key], (int, float)) and 0 <= m[key] <= 10):
                    out.append(f"{where}: stage mark {name} {key} must be metres (0-10)")
            if before is None and "gone" in m:
                out.append(f"{where}: stage mark {name}: gone only belongs in a shot's stage update")
            if before is not None and m.get("gone"):
                if name not in before:
                    out.append(f"{where}: stage mark {name} is gone but not on the stage here")
            elif (before is None or name not in before) and not {"x", "z"} <= set(m):
                out.append(f"{where}: stage mark {name} " + ("needs x and z" if before is None else
                           "is new on the stage here (or back after gone) and needs x and z"))
            good.append({k: v for k, v in m.items() if k not in bad})
        names = [_name(m) for m in good]
        if len(set(names)) != len(names):
            out.append(f"{where}: stage mark listed twice")
        return good

    def facings(where: str, marks: list[dict], said: set) -> None:
        """A facing that names a mark must name another mark standing in this state (reported once per mark)."""
        names = {_name(m) for m in marks}
        for m in marks:
            facing = m.get("facing")
            if ("facing" in m and facing not in FACINGS and (facing not in names or facing == _name(m))
                    and (_name(m), facing) not in said):
                said.add((_name(m), facing))
                out.append(f"{where}: stage mark {_name(m)} facing {facing!r} must be 镜头/后/左/右 "
                           f"or the name of another mark on the stage here")

    for loc in s.get("locations", []):
        if not isinstance(loc, dict) or "stage" not in loc:
            continue
        where, said = f"location {loc.get('id')}", set()
        running = check(where, loc["stage"], "location", None)
        facings(where, running, said)
        if not _marks(loc):
            continue                                  # its shots' updates are reported below
        for x in shots:                               # each update against the marks standing when it happens
            if x.get("location") == loc.get("id") and "stage" in x:
                running = apply(running, check(str(x.get("id")), x["stage"], "shot", {_name(m) for m in running}))
                facings(str(x.get("id")), running, said)
    for x in shots:
        if "stage" in x:
            if not has_stage(s, x.get("location")):
                out.append(f"{x.get('id')}: stage updates need a stage on location {x.get('location')}")
            elif not x.get("changes"):
                out.append(f"{x.get('id')}: a stage update is a lasting change; say it in changes too")
    return out


def _after(s: dict, after: str) -> list[dict]:
    """The marks once shot `after`'s own update has been applied."""
    shot = next(x for x in s["shots"] if x["id"] == after)
    return apply(marks_at(s, shot), _marks(shot))


def describe(s: dict, location: str, after: str | None) -> list[str]:
    """One state of the stage in words, for the model that draws its diagram: the floor, the order from left to right
    and from near to far, then each mark with its place in metres and percent, size, pose and facing."""
    loc = location_of(s, location)
    marks = _after(s, after) if after else marks_at(s, None, location)
    width, depth = float(_stage(loc).get("width", 6)), float(_stage(loc).get("depth", 5))
    cast = [c["id"] for c in s.get("cast", [])]
    names = labels(s)

    def label(name: str) -> str:
        return f"「{names.get(name, name)}」"

    out = [f"场地：宽 {width:g} 米（左右），深 {depth:g} 米（前后）。主机位在场地前边的正中间，朝后墙拍；左右都以主机位看过去为准。"]
    if not marks:
        return out + ["场地里没有人，也没有要标的东西。"]
    if len(marks) > 1:
        out.append("从左到右依次是：" + "、".join(label(_name(m)) for m in sorted(marks, key=lambda m: m["x"])) + "。")
        out.append("从近（靠镜头）到远（靠后墙）依次是："
                   + "、".join(label(_name(m)) for m in sorted(marks, key=lambda m: m["z"])) + "。")
    for m in marks:
        at = (f"中心离左边 {round(m['x'] * width, 1):g} 米（宽度的 {m['x'] * 100:.0f}%），"
              f"离前边 {round(m['z'] * depth, 1):g} 米（深度的 {m['z'] * 100:.0f}%）")
        facing = m.get("facing")
        if m.get("who"):
            # colours follow the cast order, so a person keeps one colour in every state of the location
            colour = PEOPLE_COLORS[cast.index(m["who"]) % len(PEOPLE_COLORS)] if m["who"] in cast else PEOPLE_COLORS[0]
            toward = {"镜头": "面朝镜头，肤色的脸上画两只眼睛", "后": "背对镜头，整个头涂成深棕色的后脑勺，不画脸", "左": "面朝画面左边，肤色的侧脸，只在靠左一侧画一只眼睛",
                      "右": "面朝画面右边，肤色的侧脸，只在靠右一侧画一只眼睛"}.get(facing) or (f"面朝{label(facing)}" if facing else "没写朝向，画没有五官的脸，不画箭头")
            out.append(f"- 人{label(m['who'])}，{colour}：{at}；姿势：{m.get('pose') or '站'}；{toward}。")
        else:
            size = [f"宽 {round(float(m.get('w', 0.12)) * width, 2):g} 米", f"深 {round(float(m.get('d', 0.12)) * depth, 2):g} 米",
                    f"高 {float(m.get('h', 0.8)):g} 米"] + ([f"底边离地 {m['y']:g} 米"] if m.get("y") else [])
            out.append(f"- 物件{label(m['item'])}，灰褐色方块：{at}；{'、'.join(size)}"
                       + (f"；正面朝{facing if facing in FACINGS else label(facing)}" if facing else "") + "。")
    return out


def labels(s: dict) -> dict[str, str]:
    """{cast id: the name written beside that person on the diagrams}."""
    return {c["id"]: c.get("name") or c["id"] for c in s.get("cast", [])}


def updated(s: dict, after: str) -> str:
    """What shot `after`'s update did to the marks: who and what moved or came, who and what is gone."""
    names = labels(s)
    marks = _marks(next(x for x in s["shots"] if x["id"] == after))
    label = lambda m: f"「{names.get(_name(m), _name(m))}」"
    moved, gone = [label(m) for m in marks if not m.get("gone")], [label(m) for m in marks if m.get("gone")]
    return "；".join(filter(None, [f"{'、'.join(moved)}按下面写的重新画" if moved else "",
                                  f"去掉{'、'.join(gone)}" if gone else ""])) or "没有标记变动"


def changes_before(s: dict, shot: dict) -> list[tuple[str, str]]:
    """(shot id, change) of every lasting change (`changes`) at the shot's location before it, in order."""
    out = []
    for x in s.get("shots", []):
        if x.get("id") == shot.get("id"):
            break
        if x.get("location") == shot.get("location") and x.get("changes"):
            out.append((x["id"], x["changes"]))
    return out
