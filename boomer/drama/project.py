r"""A drama-ad project folder: the brief, the creative files, generated media and the final cut.

<work folder>/<name>/   (the work folder is named for each job: --data DIR / VIDEO_BOOMER_DATA, or a project
                         given as a full path; see boomer.common.data_dir)
  brief.json                 inputs: direction text, aspect, length limit, sample video/script, asset images
  analysis/sample_sheets/    the sample video at 2 fps on labelled sheets, sample_transcript.json its dialogue (Gemini ASR)
  analysis/sample.json       the main agent's breakdown of the sample video (reference only, never copied)
  analysis/assets.json       the main agent's description of every asset image (who/what it is, how it can be used)
  concepts.md                divergent concepts (the main agent)
  review/*.md                the main agent's review notes; review/viewer.md (written by check) is the script as a
                             first-time viewer gets it, for a blind read by a fresh subagent, recorded in
                             review/blind_script.md (images runs only once the current version passed);
                             review/viewer_final.md (written by review) the same for the cut, recorded in
                             review/blind_final.md
  script.json                current shot script, written by the main agent (docs/drama-script-spec.md); every
                             checked version is kept as script.v<N>.json
  plates/<location>.png      location plates (Codex image_gen), reused as references for keyframes
  masters/<location>.png     staging masters: the location's people in its blocking, wide (character sheets + plate
                             as references); a reference for every keyframe there with people in it
  keyframes/<shot>.png       first frames (Codex image_gen, character sheets + plate + master as references)
  clips/<shot>.mp4           Magi-2 clips (+ <shot>.qa.json speech timing and checks, <shot>.src.json when cut out
                             of a clip group, <shot>.first.png when a solo re-shoot starts from the old clip's opening)
  clips/groups/              clip-group generations, their prompts and cut reports
  cover.png                  cover (Codex image_gen)
  review/keyframes.jpg       plates, masters, keyframes and cover on one sheet
  edl.json                   edit decision list: trims and subtitles per shot (editable)
  final/                     the deliverables
  state.json                 generation ids, so an interrupted run can pick up its submissions
"""
from __future__ import annotations

import json
import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from boomer.common import data_dir

ROOT = Path(__file__).resolve().parents[2]
ASSETS = ROOT / "assets"
ASPECTS = {"16:9": (1920, 1080), "9:16": (1080, 1920)}
_STATE_LOCK = threading.Lock()


def cache_dir() -> Path:
    """Shared by the work folder's projects: snow matte, light copies of big reference images."""
    return data_dir() / "_cache"


@contextmanager
def file_lock(path: Path, timeout: float = 120):
    """Exclusive across processes (e.g. `keyframes` and `cover` running side by side on one project); the OS drops
    it if the process dies. Not re-entrant: callers also hold a thread lock."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as stream:
        deadline = time.monotonic() + timeout
        while True:
            try:
                stream.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise TimeoutError(f"another process holds {path}") from None
                time.sleep(0.05)
        try:
            yield
        finally:
            stream.seek(0)
            if os.name == "nt":
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream, fcntl.LOCK_UN)


def read(path: Path, default=None):
    for attempt in range(20):       # Windows briefly refuses the open while another process replaces the file
        try:
            return json.loads(Path(path).read_text(encoding="utf-8"))
        except FileNotFoundError:
            if default is not None:
                return default
            raise
        except PermissionError:
            if attempt == 19:
                raise
            time.sleep(0.05)


def write(path: Path, value) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2)
    tmp.write_text(text, encoding="utf-8")
    for attempt in range(20):       # Windows refuses the replace while another thread is reading the file
        try:
            os.replace(tmp, path)
            break
        except PermissionError:
            if attempt == 19:
                raise
            time.sleep(0.05)
    return path


class Project:
    def __init__(self, name_or_path: str | Path):
        path = Path(name_or_path)
        self.dir = path.resolve() if path.is_absolute() or path.exists() else data_dir() / str(name_or_path)
        self.name = self.dir.name

    def path(self, *parts) -> Path:
        return self.dir.joinpath(*parts)

    @property
    def brief(self) -> dict:
        return read(self.path("brief.json"))

    @property
    def size(self) -> tuple[int, int]:
        return ASPECTS[self.brief["aspect"]]

    def script(self) -> dict:
        return read(self.path("script.json"))

    def snapshot_script(self) -> Path | None:
        """Keep the current script.json as the next script.v<N>.json unless the newest version already holds it
        (the main agent edits script.json in place; `check` calls this, so every checked version can be looked up)."""
        current = self.path("script.json")
        if not current.exists():
            return None
        versions = sorted(self.dir.glob("script.v*.json"), key=lambda p: int(p.stem.split(".v")[1]))
        if versions and versions[-1].read_bytes() == current.read_bytes():
            return versions[-1]
        n = 1 + (int(versions[-1].stem.split(".v")[1]) if versions else 0)
        target = self.path(f"script.v{n}.json")
        target.write_bytes(current.read_bytes())
        return target

    def state(self) -> dict:
        return read(self.path("state.json"), {})

    def remember(self, key: str, value) -> None:
        """Read-modify-write of one state.json key, locked across threads and processes: two commands on one
        project (keyframes + cover, clips + a keyframe fix) must not drop each other's generation ids."""
        with _STATE_LOCK, file_lock(self.path("state.json.lock")):
            state = self.state()
            state[key] = value
            write(self.path("state.json"), state)

    def assets(self) -> list[dict]:
        """Asset images listed in the brief: [{"id": file stem, "path": str}]."""
        return self.brief.get("assets", [])

    def asset_path(self, asset_id: str) -> Path:
        for row in self.assets():
            if row["id"] == asset_id:
                return Path(row["path"])
        raise KeyError(f"asset {asset_id!r} is not in the brief (known: {[a['id'] for a in self.assets()]})")


IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}


def collect_assets(sources: list[str]) -> list[dict]:
    rows, seen = [], set()
    for source in sources:
        source = Path(source)
        files = sorted(p for p in source.iterdir() if p.suffix.lower() in IMAGE_SUFFIXES) if source.is_dir() else [source]
        for f in files:
            asset_id = f.stem
            while asset_id in seen:
                asset_id += "_"
            seen.add(asset_id)
            rows.append({"id": asset_id, "path": str(f.resolve())})
    return rows
