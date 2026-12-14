"""Image generation through Codex's built-in image_gen tool (the `imagegen` skill), driven headless with `codex exec`.

Codex bills the ChatGPT login of the Codex app, so no API key is needed. Each call runs one ephemeral Codex turn
that calls image_gen exactly once; the result lands in $CODEX_HOME/generated_images/<thread_id>/ and is copied to
`dst`, center-cropped to the exact aspect ratio. Reference images are attached in order (Image 1, Image 2, ...).

The Codex executable is $CODEX_EXE, `codex` on PATH, or the codex.exe bundled with the newest installed Codex app.
"""
from __future__ import annotations

import glob
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

ASPECTS = ("16:9", "9:16", "1:1", "4:3", "3:4", "3:2", "2:3")
_ORIENTATION = {"16:9": "wide landscape", "9:16": "tall vertical portrait", "1:1": "square", "4:3": "landscape",
                "3:4": "portrait", "3:2": "landscape", "2:3": "portrait"}
_IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp")
MAX_REFS = 5   # the built-in image_gen tool rejects more reference images


class ImageFailed(RuntimeError):
    pass


def _version_key(path: str) -> list[int]:
    m = re.search(r"OpenAI\.Codex_([\d.]+)_", path)
    return [int(x) for x in m.group(1).split(".")] if m else []


def codex_exe() -> str:
    if os.environ.get("CODEX_EXE"):
        return os.environ["CODEX_EXE"]
    found = shutil.which("codex")
    if found:
        return found
    bundled = glob.glob(r"C:\Program Files\WindowsApps\OpenAI.Codex_*\app\resources\codex.exe")
    if bundled:
        return max(bundled, key=_version_key)
    raise FileNotFoundError("Codex not found: install the Codex app or set CODEX_EXE to codex.exe")


def codex_home() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def _instructions(prompt: str, aspect: str, n_refs: int) -> str:
    refs = (f"The {n_refs} attached image(s) are reference images, in order Image 1..Image {n_refs}; pass them to "
            "image_gen as references and keep the people's faces, hair and outfits exactly as in them.\n"
            if n_refs else "")
    return ("Use the imagegen skill in built-in mode: call the built-in image_gen tool exactly once with the prompt "
            "below, verbatim, no rewriting or additions. Do not run commands, do not copy or edit files, do not ask "
            "questions; reply 'done' after the tool returns.\n"
            f"{refs}"
            f"Output aspect ratio {aspect} ({_ORIENTATION.get(aspect, 'landscape')}), full-frame, no borders.\n\n"
            f"PROMPT:\nAspect ratio {aspect}, {_ORIENTATION.get(aspect, 'landscape')} frame.\n{prompt}")


def fit_aspect(path: Path, aspect: str) -> None:
    """Center-crop in place to the exact ratio (the tool returns sizes like 1672x941 for 16:9)."""
    from PIL import Image
    w_r, h_r = (int(x) for x in aspect.split(":"))
    with Image.open(path) as im:
        im.load()
        w, h = im.size
        if abs(w * h_r - h * w_r) <= max(w_r, h_r):
            return
        if w * h_r > h * w_r:
            nw = h * w_r // h_r
            box = ((w - nw) // 2, 0, (w - nw) // 2 + nw, h)
        else:
            nh = w * h_r // w_r
            box = (0, (h - nh) // 2, w, (h - nh) // 2 + nh)
        im.crop(box).save(path)


def generate(prompt: str, dst: Path, refs: list[Path] | None = None, aspect: str = "16:9", timeout: float = 1200,
             effort: str = "low", on_thread=None) -> Path:
    """Generate one image to `dst` (PNG). `on_thread(thread_id)` gets each Codex thread id (for logging)."""
    if aspect not in ASPECTS:
        raise ValueError(f"aspect must be one of {ASPECTS}")
    refs = [Path(r).resolve() for r in refs or []]
    if len(refs) > MAX_REFS:
        raise ValueError(f"image_gen accepts at most {MAX_REFS} reference images, got {len(refs)}")
    for r in refs:
        if not r.exists():
            raise FileNotFoundError(r)
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        return _generate_once(prompt, dst, refs, aspect, timeout, effort, on_thread)
    except subprocess.TimeoutExpired as error:
        raise ImageFailed(f"{dst.name}: timed out after {timeout:g}s") from error


def _generate_once(prompt, dst: Path, refs: list[Path], aspect: str, timeout: float, effort: str, on_thread) -> Path:
    cmd = [codex_exe(), "exec", "--skip-git-repo-check", "--dangerously-bypass-approvals-and-sandbox", "--ephemeral",
           "--json", "-c", f'model_reasoning_effort="{effort}"']
    for r in refs:
        cmd += ["-i", str(r)]
    cmd.append("-")   # prompt from stdin (-i takes several values and would swallow a positional prompt)
    with tempfile.TemporaryDirectory(prefix="codex-img-") as work:
        proc = subprocess.run(cmd, input=_instructions(prompt, aspect, len(refs)),
                              cwd=work, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=timeout)
    thread, said, errors = None, "", []
    for line in proc.stdout.splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get("type") == "thread.started":
            thread = ev.get("thread_id")
            if on_thread:
                on_thread(thread)
        elif ev.get("type") in ("error", "turn.failed"):
            errors.append(str(ev.get("message") or ev.get("error") or ev)[:300])
        elif ev.get("type") == "item.completed" and (ev.get("item") or {}).get("type") == "agent_message":
            said = ev["item"].get("text") or said
    if not thread:
        raise ImageFailed(f"codex exited {proc.returncode}: {(proc.stderr or proc.stdout)[-400:]}")
    out_dir = codex_home() / "generated_images" / thread
    images = sorted((f for f in out_dir.glob("*") if f.suffix.lower() in _IMAGE_SUFFIXES),
                    key=lambda f: f.stat().st_mtime) if out_dir.exists() else []
    if not images:
        raise ImageFailed("no image generated: " + ("; ".join(errors) or said or f"exit {proc.returncode}")[:400])
    tmp = dst.with_name(dst.stem + ".download" + dst.suffix)
    if images[-1].suffix.lower() == dst.suffix.lower():
        shutil.copyfile(images[-1], tmp)
    else:
        from PIL import Image
        with Image.open(images[-1]) as im:
            im.convert("RGB").save(tmp)
    fit_aspect(tmp, aspect)
    tmp.replace(dst)
    return dst
