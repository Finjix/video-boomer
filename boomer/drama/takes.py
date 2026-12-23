"""The versions of a shot: every clip a reshoot replaces is kept, so the best one can be put back.

clips/takes/<shot>/v<N>/ holds a version's clip with its listening and picture records. File times are kept, so the
verdicts recorded for a version (tied to its clip, see project.version) still hold when it is put back.
"""
from __future__ import annotations

import shutil
from pathlib import Path

from boomer.drama.project import Project, read, version, write

REVIEW = (".qa.json", ".sheet.jpg", ".audio.wav", ".asr.json", ".look.json", ".look.jpg")


def refs_path(p: Project, sid: str) -> Path:
    """The reference list of the take behind the shot's clip: its group's when it was cut out of a group take, its own
    when it was shot alone or is a kept version put back (the group may have been shot again since)."""
    src = read(p.path("clips", f"{sid}.src.json"), {})
    if src.get("group") and not src.get("kept"):
        return p.path("clips", "groups", f"{src['group']}.refs.json")
    return p.path("clips", f"{sid}.refs.json")


def versions(p: Project, sid: str) -> dict[int, Path]:
    """{N: the kept clip}, oldest first."""
    found = p.path("clips", "takes", sid).glob(f"v*/{sid}.mp4")
    return dict(sorted((int(f.parent.name[1:]), f) for f in found if f.parent.name[1:].isdigit()))


def keep(p: Project, sid: str) -> int | None:
    """Keep the shot's current clip and its records; a version already kept only gets its records brought up to date.
    Returns its number, None without a clip."""
    clip = p.path("clips", f"{sid}.mp4")
    if not clip.exists():
        return None
    kept = versions(p, sid)
    n = next((k for k, f in kept.items() if version(f) == version(clip)), None)
    new = n is None
    if new:
        n = max(kept, default=0) + 1
    folder = p.path("clips", "takes", sid, f"v{n}")
    folder.mkdir(parents=True, exist_ok=True)
    for suffix in REVIEW:
        if clip.with_suffix(suffix).exists():
            shutil.copy2(clip.with_suffix(suffix), folder)
    if new:
        refs = refs_path(p, sid)
        if refs.exists():
            shutil.copy2(refs, folder / f"{sid}.refs.json")
        src = read(clip.with_suffix(".src.json"), {})
        if src:
            if not src.get("kept"):         # how its group take was split, which a later group take overwrites
                info = read(p.path("clips", "groups", f"{src['group']}.json"), {})
                src["kept"] = {k: info.get(k, []) for k in ("planned", "cuts")}
            write(folder / f"{sid}.src.json", src)
        tmp = folder / "clip.tmp"           # the clip last: a version without one was never finished
        shutil.copy2(clip, tmp)
        tmp.replace(folder / clip.name)
    return n


def pick(p: Project, sid: str, n: int) -> None:
    """Put version `n` back as the shot's clip, with its records. The current clip is kept first."""
    current = keep(p, sid)
    kept = versions(p, sid)
    if n not in kept:
        raise ValueError(f"{sid}: no version {n} (kept: {', '.join(map(str, kept)) or 'none'})")
    if n == current:
        return
    clip = p.path("clips", f"{sid}.mp4")
    for suffix in (*REVIEW, ".src.json", ".refs.json"):
        clip.with_suffix(suffix).unlink(missing_ok=True)
        saved = kept[n].with_suffix(suffix)
        if saved.exists():
            shutil.copy2(saved, clip.with_suffix(suffix))
    tmp = clip.with_suffix(".pick.mp4")
    shutil.copy2(kept[n], tmp)
    tmp.replace(clip)
