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


DATA_ENV = "VIDEO_BOOMER_DATA"


class NoDataDir(SystemExit):
    pass


def data_dir() -> Path:
    """The work folder of this run (drama projects, downloads, scratch files), never inside the repository.

    There is no fixed default: the user names it for every job. The commands take it as `--data DIR` (which sets
    VIDEO_BOOMER_DATA for this process and its children), or from a project given as a full path (its parent)."""
    configured = os.environ.get(DATA_ENV)
    if not configured:
        raise NoDataDir("no work folder: pass --data D:\\folder (or set VIDEO_BOOMER_DATA, or give the project "
                        "as a full path such as D:\\folder\\NAME)")
    return Path(configured).resolve()


def use_data_dir(folder: str | Path) -> Path:
    """Make `folder` this run's work folder (inherited by child processes)."""
    path = Path(folder).resolve()
    os.environ[DATA_ENV] = str(path)
    return path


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
