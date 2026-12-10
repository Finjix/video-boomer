"""Per-user settings folder and small JSON/log helpers."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path


NAME = "video-boomer"
CARRIED_OVER = ("settings.json", "playbook-private.md")


def home() -> Path:
    """Per-user settings (settings.json, playbook-private.md), outside the repository; VIDEO_BOOMER_HOME overrides it.

    Deliberately not under AppData: the Claude and Codex desktop apps are MSIX packages, and Windows redirects what
    their child processes write into %APPDATA% to a private per-app copy
    (%LOCALAPPDATA%\\Packages\\<app>\\LocalCache\\Roaming\\...), so a folder there differs by which app started boomer.
    The user profile folder itself is not redirected, so every process on the account sees the same files."""
    configured = os.environ.get("VIDEO_BOOMER_HOME")
    if configured:
        return Path(configured).resolve()
    path = Path.home() / ".video-boomer"
    if not path.exists():
        _carry_over(path)
    return path


def _old_homes() -> list[Path]:
    """The earlier %APPDATA%\\video-boomer as this process sees it, and every packaged app's redirected copy."""
    found = []
    if os.environ.get("APPDATA"):
        found.append(Path(os.environ["APPDATA"]) / NAME)
    packages = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local") / "Packages"
    try:
        for package in sorted(packages.iterdir()):
            found.append(package / "LocalCache" / "Roaming" / NAME)
    except OSError:
        pass
    return found


def _carry_over(path: Path) -> None:
    """First use of `path`: copy in the newest of each carried-over file from the old folders, never overwriting."""
    old = _old_homes()
    for name in CARRIED_OVER:
        candidates = []
        for folder in old:
            try:
                candidates.append((folder.joinpath(name).stat().st_mtime, folder / name))
            except OSError:
                pass
        if not candidates:
            continue
        source = max(candidates)[1]
        target = path / name
        try:
            path.mkdir(parents=True, exist_ok=True)
            with open(target, "xb") as out:
                out.write(source.read_bytes())
            os.utime(target, (source.stat().st_atime, source.stat().st_mtime))
            log(f"video-boomer: copied {source} -> {target}")
        except FileExistsError:
            pass
        except OSError as error:
            log(f"video-boomer: could not copy {source}: {error}")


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
