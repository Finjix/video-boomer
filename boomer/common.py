"""The work folder shared by this run and its child processes."""
from __future__ import annotations

import os
from pathlib import Path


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
