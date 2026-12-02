"""Per-user settings folder and small JSON/log helpers."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path


def home() -> Path:
    """Per-user settings (credentials, login browser profile), outside the repository."""
    configured = os.environ.get("VIDEO_BOOMER_HOME")
    if configured:
        return Path(configured).resolve()
    base = os.environ.get("APPDATA")
    return (Path(base) if base else Path.home() / ".config") / "video-boomer"


def settings() -> dict:
    """Per-user settings in <home>/settings.json (e.g. {"data_dir": "D:\test"})."""
    try:
        return read(home() / "settings.json")
    except FileNotFoundError:
        return {}


def data_dir() -> Path:
    """Where generated media lives (drama projects, downloads, scratch files): never inside the repository.

    VIDEO_BOOMER_DATA overrides the `data_dir` setting; without either it falls back to the repository's
    ignored folders, so a fresh checkout still works."""
    configured = os.environ.get("VIDEO_BOOMER_DATA") or settings().get("data_dir")
    return Path(configured).resolve() if configured else Path(__file__).resolve().parents[1] / "projects"


def read(path: Path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write(path: Path, value) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)
