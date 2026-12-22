"""Staging diagrams drawn from the script: where people, doors and props are, for the video model and the reviewer.

A location's `stage` lists marks on its floor, seen from the main camera: x from 0 (left) to 1 (right), z from 0
(near the camera) to 1 (the back wall). A shot's own `stage` moves, adds or removes marks from that shot on (a lasting
change). Each state is drawn once as stage/<location>.png (the opening) or stage/<location>@<shot>.png (after that
shot): a plan from above on the left and a flat sketch from the main camera on the right, plain shapes and names only,
so the generated picture borrows the positions and none of the look.
"""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

from boomer.drama.project import ASSETS, Project, read, write

FONT = ASSETS / "fonts" / "source-han-sans-sc" / "SourceHanSansSC-Heavy.otf"
SIZE = (1800, 900)                    # two 900x900 panels, 2:1 (Seedance takes 2:5-5:2)
PEOPLE_COLORS = ["#d94841", "#2f6fdf", "#e0a100", "#2e9e5b", "#8e44ad", "#e67e22", "#16a6b6", "#c2185b"]
HEIGHTS = {"站": 1.7, "坐": 1.2, "蹲": 1.0, "跪": 1.1, "趴": 0.5, "躺": 0.45}
FACINGS = {"镜头": (0, -1), "后": (0, 1), "左": (-1, 0), "右": (1, 0)}
HAIR = "#4a3a30"                      # the head of a person facing away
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


def path(p: Project, location: str, after: str | None = None) -> Path:
    return p.path("stage", f"{location}@{after}.png" if after else f"{location}.png")


def states(s: dict) -> list[tuple[str, str | None]]:
    """(location, shot id after which the state holds; None = opening) for every state to draw."""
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


def draw_all(p: Project, s: dict) -> list[Path]:
    """Draw every state whose marks changed since it was last drawn; returns all the diagrams."""
    return [draw(p, s, loc, after) for loc, after in states(s)]


def draw(p: Project, s: dict, location: str, after: str | None) -> Path:
    marks = _after(s, after) if after else marks_at(s, None, location)
    loc = location_of(s, location)
    names = {c["id"]: c.get("name") or c["id"] for c in s.get("cast", [])}
    width = float(_stage(loc).get("width", 6))
    depth = float(_stage(loc).get("depth", 5))
    # colours follow the cast order, so a person keeps one colour in every state of the location
    data = {"marks": marks, "names": {m["who"]: names.get(m["who"], m["who"]) for m in marks if m.get("who")},
            "order": [c["id"] for c in s.get("cast", [])], "width": width, "depth": depth,
            "aspect": p.brief.get("aspect")}
    dst = path(p, location, after)
    digest = hashlib.sha1(json.dumps(data, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    note = dst.with_suffix(".json")
    if dst.exists() and read(note, {}).get("digest") == digest:
        return dst
    _render(data, dst)
    write(note, {"digest": digest})
    return dst


def _after(s: dict, after: str) -> list[dict]:
    """The marks once shot `after`'s own update has been applied."""
    shot = next(x for x in s["shots"] if x["id"] == after)
    return apply(marks_at(s, shot), _marks(shot))


def _render(data: dict, dst: Path) -> None:
    from PIL import Image
    order = data.get("order") or []
    people = [m["who"] for m in data["marks"] if m.get("who")]
    color = {who: PEOPLE_COLORS[(order.index(who) if who in order else len(order) + i) % len(PEOPLE_COLORS)]
             for i, who in enumerate(people)}
    img = Image.new("RGB", SIZE, "#eceae4")
    img.paste(_plan(data, color), (0, 0))
    img.paste(_front(data, color), (SIZE[0] // 2, 0))
    from PIL import ImageDraw
    ImageDraw.Draw(img).line([(SIZE[0] // 2, 30), (SIZE[0] // 2, SIZE[1] - 30)], fill="#bbb", width=2)
    dst.parent.mkdir(parents=True, exist_ok=True)
    img.save(dst)


class _Labels:
    """Text that never covers other text: a label moves up (then down) until it is clear."""
    def __init__(self, draw, font):
        self.draw, self.font, self.boxes = draw, font, []

    def put(self, xy, text, fill, halo):
        x, y = xy
        for k in range(12):
            dy = (k + 1) // 2 * (1 if k % 2 else -1) * 30
            box = self.draw.textbbox((x, y + dy), text, font=self.font, stroke_width=3)
            if not any(box[0] < b[2] and b[0] < box[2] and box[1] < b[3] and b[1] < box[3] for b in self.boxes):
                break
        self.boxes.append(box)
        self.draw.text((x, y + dy), text, font=self.font, fill=fill, stroke_width=3, stroke_fill=halo)


def _label(data: dict, m: dict) -> str:
    return data["names"].get(m["who"], m["who"]) if m.get("who") else m["item"]


def _plan(data: dict, color: dict):
    """The floor from above, the main camera at the bottom looking up."""
    from PIL import Image, ImageDraw, ImageFont
    W, D = data["width"], data["depth"]
    img = Image.new("RGB", (SIZE[0] // 2, SIZE[1]), "#eceae4")
    draw = ImageDraw.Draw(img)
    labels = _Labels(draw, ImageFont.truetype(str(FONT), 28))
    side = 700
    scale = side / max(W, D)
    rw, rd = W * scale, D * scale
    x0, y0 = 100 + (side - rw) / 2, 50 + (side - rd) / 2
    px = lambda m: x0 + float(m["x"]) * rw
    pz = lambda m: y0 + (1 - float(m["z"])) * rd
    draw.rectangle([x0, y0, x0 + rw, y0 + rd], fill="#fbfaf7", outline="#555", width=4)
    for k in range(1, 5):
        draw.line([x0 + rw * k / 5, y0, x0 + rw * k / 5, y0 + rd], fill="#e1ded6", width=1)
        draw.line([x0, y0 + rd * k / 5, x0 + rw, y0 + rd * k / 5], fill="#e1ded6", width=1)
    cam = (x0 + rw / 2, y0 + rd + 60)
    draw.polygon([cam, (cam[0] - rw * 0.42, y0 + rd), (cam[0] + rw * 0.42, y0 + rd)], fill="#dcd8ce")
    draw.rectangle([cam[0] - 26, cam[1] - 14, cam[0] + 26, cam[1] + 14], fill="#333")
    labels.put((cam[0] + 36, cam[1] - 20), "主机位", "#333", "#eceae4")
    for m in data["marks"]:
        if m.get("item"):
            w, d = float(m.get("w", 0.12)) * rw, max(8.0, float(m.get("d", 0.12)) * rd)
            box = [px(m) - w / 2, pz(m) - d / 2, px(m) + w / 2, pz(m) + d / 2]
            draw.rectangle(box, fill="#b9b2a2", outline="#6b6455", width=3)
    for m in [m for m in data["marks"] if m.get("who")]:
        cx, cy, r = px(m), pz(m), 22
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=color[m["who"]], outline="#222", width=3)
        dx, dz = _facing(m, data["marks"])
        if dx or dz:
            n = math.hypot(dx, dz)
            ux, uy = dx / n, -dz / n
            tip = (cx + ux * (r + 32), cy + uy * (r + 32))
            draw.line([(cx, cy), tip], fill="#222", width=6)
            ang = math.atan2(uy, ux)
            draw.polygon([tip, (tip[0] - 18 * math.cos(ang - 0.5), tip[1] - 18 * math.sin(ang - 0.5)),
                          (tip[0] - 18 * math.cos(ang + 0.5), tip[1] - 18 * math.sin(ang + 0.5))], fill="#222")
    for m in data["marks"]:
        if m.get("item"):
            d = max(8.0, float(m.get("d", 0.12)) * rd)
            labels.put((px(m) - float(m.get("w", 0.12)) * rw / 2 + 4, pz(m) - d / 2 - 34), _label(data, m),
                       "#3c372e", "#fbfaf7")
        else:
            labels.put((px(m) + 26, pz(m) + 2), _label(data, m), color[m["who"]], "#fbfaf7")
    return img


def _front(data: dict, color: dict):
    """A flat sketch of the same marks from the main camera: who is left or right, near or far, standing or not."""
    from PIL import Image, ImageDraw, ImageFont
    W, D = data["width"], data["depth"]
    pw, ph = SIZE[0] // 2, SIZE[1]
    img = Image.new("RGB", (pw, ph), "#eceae4")
    draw = ImageDraw.Draw(img)
    labels = _Labels(draw, ImageFont.truetype(str(FONT), 28))
    small = ImageFont.truetype(str(FONT), 24)
    back = 0.8 * W                                  # the camera stands this far in front of the near edge (m)
    focal = 1.02 * pw * back / W
    eye, horizon = 1.5, ph * 0.36
    sx = lambda x, z: pw / 2 + focal * (x - W / 2) / (z + back)
    sy = lambda y, z: horizon - focal * (y - eye) / (z + back)
    draw.polygon([(sx(0, 0), sy(0, 0)), (sx(W, 0), sy(0, 0)), (sx(W, D), sy(0, D)), (sx(0, D), sy(0, D))],
                 fill="#f6f4ef", outline="#777")
    draw.polygon([(sx(0, D), sy(0, D)), (sx(W, D), sy(0, D)), (sx(W, D), sy(2.6, D)), (sx(0, D), sy(2.6, D))],
                 fill="#e3dfd5", outline="#777")
    tags = []
    for m in sorted(data["marks"], key=lambda m: -float(m.get("z", 0.5))):
        x, z = float(m["x"]) * W, float(m["z"]) * D
        if m.get("item"):
            w = float(m.get("w", 0.12)) * W
            y, h = float(m.get("y", 0)), float(m.get("h", 0.8))
            box = [sx(x - w / 2, z), sy(y + h, z), sx(x + w / 2, z), sy(y, z)]
            draw.rectangle(box, fill="#cfc8b8", outline="#6b6455", width=3)
            tags.append(((box[0] + 4, box[1] + 2), m, "#3c372e"))
            continue
        h = next((v for k, v in HEIGHTS.items() if k in m.get("pose", "")), 1.7)
        half, head = 0.24, 0.26
        body = [sx(x - half, z), sy(h - head, z), sx(x + half, z), sy(0, z)]
        draw.rounded_rectangle(body, radius=max(4, (body[2] - body[0]) / 3), fill=color[m["who"]], outline="#222",
                               width=3)
        cx, r = sx(x, z), (sx(x + head / 2, z) - sx(x - head / 2, z)) / 2
        cy = sy(h - head / 2, z)
        dx, dz = _facing(m, data["marks"])
        toward = dz < 0 and abs(dz) >= abs(dx)              # facing the camera: both eyes
        away = dz > 0 and abs(dz) >= abs(dx)                # facing away: the back of the head, all hair
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=HAIR if away else "#f1d3b5", outline="#222", width=3)
        # sideways: one eye on that side; no facing given (or none to resolve): a plain face, no direction
        for side in (-1, 1) if toward else () if away or not dx else (1,) if dx > 0 else (-1,):
            ex = cx + side * r * (0.38 if toward else 0.55)
            draw.ellipse([ex - r * 0.13, cy - r * 0.2, ex + r * 0.13, cy + r * 0.06], fill="#222")
        tags.append(((cx - r, sy(h, z) - 40), m, color[m["who"]]))
    small_labels = _Labels(draw, small)
    for xy, m, fill in tags:
        if m.get("item"):
            small_labels.put(xy, _label(data, m), fill, "#f6f4ef")
        else:
            labels.put(xy, _label(data, m), fill, "#f6f4ef")
    return img


def _facing(m: dict, marks: list[dict]) -> tuple[float, float]:
    """(dx, dz) of where a person faces: 镜头/后/左/右, or toward another mark by name."""
    facing = m.get("facing") or ""
    if facing in FACINGS:
        return FACINGS[facing]
    target = next((t for t in marks if _name(t) == facing), None)
    if target and target is not m:
        return float(target["x"]) - float(m["x"]), float(target["z"]) - float(m["z"])
    return 0.0, 0.0


def changes_before(s: dict, shot: dict) -> list[tuple[str, str]]:
    """(shot id, change) of every lasting change (`changes`) at the shot's location before it, in order."""
    out = []
    for x in s.get("shots", []):
        if x.get("id") == shot.get("id"):
            break
        if x.get("location") == shot.get("location") and x.get("changes"):
            out.append((x["id"], x["changes"]))
    return out
