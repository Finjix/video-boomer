"""Drama-ad workflow. Give projects as paths, or use --data DIR / VIDEO_BOOMER_DATA.

  new NAME --direction TEXT_OR_FILE [--assets DIR ...] [--sample-video MP4] [--aspect 16:9|9:16]
  analyze NAME              sample sheets, audio for direct listening and asset paths
  check NAME...             check inputs and write script.md, keeping changed script versions
  variant SRC NAME --aspect 9:16    copy the story and music for reframing
  groups NAME               show generation lengths and shot timing
  images NAME...            draw missing plates, masters, first frames and covers
  plates|masters|keyframes NAME... [--shots ID ...] [--force]
  sheet|cover NAME...       make a contact sheet or generate a cover
  clips NAME... [--shots ID ...] [--force] [--solo] [--no-qa]
                            shoot by group, split and prepare each shot for review
  qa NAME... [--shots ID ...] [--force]    local audio, sheets and subtitle timing drafts
  listen NAME... [--shots ID ...] [--force]  hear the takes with local ASR (Qwen3-ASR), beside the script
  listen NAME --sample | --final [--shots ID ...] | --range START END [--source final|sample|ID]
  note NAME JSON_OR_FILE    record what was heard in clips/<shot>.qa.json
  refs NAME [FILE ...] [--all]   list reference images to open (default: those without a valid record)
  note-refs NAME JSON_OR_FILE    record what was seen on the listed images
  edl NAME...               edit from dialogue timings and review/edl_overrides.json
  final NAME... [--rebuild] [--no-review]  render, then export review material
  review NAME...            sheets, pacing, cut checks and audio from the final MP4

Generation commands share --workers across the named projects. `clips` runs every named project's groups from one
queue in this process, all at once unless --workers caps it.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import os
import shutil
import subprocess
import sys
import threading
import traceback
from pathlib import Path

from boomer.common import DATA_ENV, data_dir, use_data_dir
from boomer.drama import creative, edit, listen, media, render, review
from boomer.drama.project import Project, collect_assets, write

MULTI = ("check", "images", "plates", "masters", "keyframes", "qa", "cover", "sheet", "edl", "final", "review")


def _work_folder(a) -> None:
    """This run's work folder: --data, else VIDEO_BOOMER_DATA, else the folder of a project given as a full path.
    It is not fixed: the user names it for every job. Child processes inherit it."""
    if a.data:
        use_data_dir(a.data)
        return
    if os.environ.get(DATA_ENV):
        return
    for name in [getattr(a, "source", None), getattr(a, "name", None), *(getattr(a, "names", None) or [])]:
        if name and (Path(name).is_absolute() or any(c in name for c in "/\\")):
            use_data_dir(Path(name).resolve().parent)
            return
    data_dir()          # stops with the "no work folder" message


def _text(path_or_text: str | None) -> str:
    if not path_or_text:
        return ""
    p = Path(path_or_text)
    return p.read_text(encoding="utf-8-sig") if p.is_file() else path_or_text


def _print_check(p: Project) -> bool:
    problems = creative.check(p)
    if problems:
        print("CHECK:\n  " + "\n  ".join(problems))
        return False
    p.snapshot_script()
    write(p.path("script.md"), creative.script_markdown(p.script()))
    print(f"CHECK: ok  {p.path('script.md')}")
    for note in creative.notes(p):
        print("note:", note)
    return True


def _generate(a, p: Project, workers: int) -> bool:
    """Run the requested stage directly. Only explicit stage inputs are needed."""
    if getattr(a, "shots", None):
        key = "locations" if a.cmd in ("plates", "masters") else "shots"
        unknown = set(a.shots) - {x["id"] for x in p.script().get(key, [])}
        if unknown:
            print(f"unknown {key}: {', '.join(sorted(unknown))}")
            return False
    if a.cmd == "cover":
        print(render.cover(p, force=a.force))
        return True
    if a.cmd == "images":
        results = render.images(p, workers=workers)
    else:
        results = getattr(render, a.cmd)(p, only=a.shots, force=a.force, workers=workers)
    failed = {k: str(v) for k, v in results.items() if isinstance(v, Exception)}
    print(json.dumps({"done": sorted(k for k in results if k not in failed), "failed": failed}, ensure_ascii=False,
                     indent=1, default=str))
    if a.cmd == "images" and "sheet" in results and not isinstance(results["sheet"], Exception):
        print("sheet:", results["sheet"])
    return not failed


def _final(a, p: Project) -> bool:
    if a.rebuild or not p.path("edl.json").exists():
        edit.build_edl(p)
    out = edit.render(p)
    info = media.probe(out)
    v = next(s for s in info["streams"] if s["codec_type"] == "video")
    print(f"{out}  {v['width']}x{v['height']} {v['r_frame_rate']} {float(info['format']['duration']):.2f}s "
          f"{int(info['format']['size']) / 1e6:.1f} MB")
    if not a.no_review:
        review.run(p, out)
        print(p.path("review", "final_review.md").read_text(encoding="utf-8"))
    return True


def _one(a, p: Project, workers: int) -> bool:
    """One project's run of a MULTI command."""
    if a.cmd == "check":
        return _print_check(p)
    elif a.cmd in ("plates", "masters", "keyframes", "qa", "images", "cover"):
        return _generate(a, p, workers)
    elif a.cmd == "sheet":
        print(render.contact_sheet(p))
    elif a.cmd == "edl":
        e = edit.build_edl(p)
        for problem in edit.check_speech_cuts(p, e):
            print("warning:", problem)
        for r in e["shots"]:
            print(f"{r['id']} {r['in']:.2f}-{r['out']:.2f} x{r.get('speed', 1.0):.2f} = {edit.span(r):.2f}s {r['music']:9} {r['qa']['status']} "
                  + " | ".join(x["text"] for x in r["subs"]))
        print(f"total {edit.total_seconds(e):.2f}s; bgm: " + ", ".join(
            f"{b['mood']}:{b.get('track')}@{b['start']:.1f}-{b['end']:.1f}" for b in e["bgm"]))
    elif a.cmd == "final":
        return _final(a, p)
    elif a.cmd == "review":
        review.run(p)
        print(p.path("review", "final_review.md").read_text(encoding="utf-8"))
    return True


def _options(a, workers: int) -> list[str]:
    """The command's options for one project of a multi-project run (its share of --workers)."""
    out = []
    if getattr(a, "shots", None):
        out += ["--shots", *a.shots]
    for flag in ("force", "no_review", "rebuild"):
        if getattr(a, flag, False):
            out.append("--" + flag.replace("_", "-"))
    if hasattr(a, "workers"):
        out += ["--workers", str(workers)]
    return out


def _clips(a) -> None:
    """Every named project's groups from one shared queue (render.clips_many), reported per project."""
    projects = [Project(d) for d in dict.fromkeys(Project(name).dir for name in a.names)]
    for p in projects:
        unknown = set(a.shots or []) - {x["id"] for x in p.script().get("shots", [])}
        if unknown:
            raise SystemExit(f"{p.name}: unknown shots: {', '.join(sorted(unknown))}")
    results = render.clips_many(projects, only=a.shots, force=a.force, workers=a.workers, solo=a.solo,
                                check=not a.no_qa)
    ok = True
    for p in projects:
        r = results[p.dir]
        failed = {k: str(v) for k, v in r.items() if isinstance(v, Exception)}
        ok = ok and not failed
        if len(projects) > 1:
            print(f"\n======== {p.name} ========")
        print(json.dumps({"done": sorted(k for k in r if k not in failed), "failed": failed}, ensure_ascii=False,
                         indent=1, default=str), flush=True)
    if not ok:
        raise SystemExit(3)


def _listen(a) -> None:
    """In this process, one project after another: the ASR model loads once."""
    try:
        for name in a.names:
            p = Project(name)
            if len(a.names) > 1:
                print(f"\n======== {p.name} ========", flush=True)
            if a.sample:
                listen.sample(p)
            elif a.final:
                listen.final(p, a.shots)
            elif a.range:
                listen.span(p, *a.range, source=a.source)
            else:
                listen.clips(p, a.shots, force=a.force)
    except (ValueError, FileNotFoundError) as error:
        raise SystemExit(f"error: {error}") from None


def _many(a) -> None:
    """Bound total workers even for uneven batches. Child processes keep each project's output identifiable."""
    projects = list(dict.fromkeys(Project(name).dir for name in a.names))
    budget = max(1, getattr(a, "workers", 2))
    if len(projects) == 1:
        if not _one(a, Project(projects[0]), budget):
            raise SystemExit(3)
        return
    if a.cmd in ("check", "sheet"):
        ok = True
        for folder in projects:
            print(f"\n======== {folder.name} ========", flush=True)
            try:
                ok = _one(a, Project(folder), 1) and ok
            except Exception:
                traceback.print_exc()
                ok = False
        if not ok:
            raise SystemExit(3)
        return

    lock = threading.Lock()
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
    share, extra = divmod(budget, len(projects))

    def relay(job: tuple[int, Path]) -> int:
        index, folder = job
        workers = max(1, share + (index < extra))
        cmd = [sys.executable, "-m", "boomer.drama", a.cmd, str(folder), *_options(a, workers)]
        with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env, encoding="utf-8",
                              errors="replace", cwd=Path(__file__).resolve().parents[2]) as proc:
            for line in proc.stdout:
                with lock:
                    print(f"[{folder.name}] {line}", end="", flush=True)
            return proc.wait()

    with cf.ThreadPoolExecutor(max_workers=min(budget, len(projects))) as pool:
        failed = [p.name for p, code in zip(projects, pool.map(relay, enumerate(projects))) if code]
    if failed:
        print(f"failed: {', '.join(failed)}")
        raise SystemExit(3)


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--data", help="this job's work folder (projects live in DATA/NAME); not needed when the "
                                       "projects are given as full paths")

    def add(name):
        return sub.add_parser(name, parents=[common])
    new = add("new"); new.add_argument("name")
    new.add_argument("--direction", required=True, help="file or text: outline / plan / direction")
    new.add_argument("--sample-video"); new.add_argument("--sample-script")
    new.add_argument("--assets", nargs="*", default=[]); new.add_argument("--aspect", choices=("16:9", "9:16"), default="16:9")
    new.add_argument("--max-seconds", type=int, default=60); new.add_argument("--notes")
    va = add("variant"); va.add_argument("source"); va.add_argument("name")
    va.add_argument("--aspect", choices=("16:9", "9:16"), required=True)
    for name in ("analyze", "groups"):
        add(name).add_argument("name")
    for name in ("check", "sheet", "edl"):
        add(name).add_argument("names", nargs="+")
    fi = add("final")
    fi.add_argument("names", nargs="+")
    fi.add_argument("--no-review", action="store_true", help="skip local review material")
    fi.add_argument("--rebuild", action="store_true", help="rebuild an existing edl.json from current clips and timings")
    add("review").add_argument("names", nargs="+")
    for name in ("plates", "masters", "keyframes", "clips", "qa"):
        g = add(name); g.add_argument("names", nargs="+"); g.add_argument("--shots", nargs="+")
        g.add_argument("--force", action="store_true")
        if name == "clips":
            g.add_argument("--workers", type=int, default=0,
                           help="generations at once across all the named projects (default 0: every group at once)")
        else:
            g.add_argument("--workers", type=int, default=8, help="parallel jobs, shared by all the named projects")
        if name == "clips":
            g.add_argument("--solo", action="store_true", help="generate the --shots one by one, not with their clip group")
            g.add_argument("--no-qa", action="store_true", help="do not run QA on the new clips")
    im = add("images"); im.add_argument("names", nargs="+"); im.add_argument("--workers", type=int, default=8)
    cv = add("cover"); cv.add_argument("names", nargs="+"); cv.add_argument("--force", action="store_true")
    li = add("listen"); li.add_argument("names", nargs="+"); li.add_argument("--shots", nargs="+")
    li.add_argument("--force", action="store_true", help="transcribe again even if this take was heard")
    li.add_argument("--sample", action="store_true", help="the sample video's sound")
    li.add_argument("--final", action="store_true", help="each shot of the exported mix, beside its subtitles")
    li.add_argument("--range", nargs=2, type=float, metavar=("START", "END"), help="a stretch, in seconds")
    li.add_argument("--source", default="final", help="for --range: final (timeline), sample or a shot id")
    for name in ("note", "note-refs"):
        g = add(name); g.add_argument("name"); g.add_argument("observations", help="JSON text or a .json file")
    rf = add("refs"); rf.add_argument("name"); rf.add_argument("files", nargs="*")
    rf.add_argument("--all", action="store_true", help="also images that already have a valid record")
    a = ap.parse_args()
    if a.cmd == "clips" and (a.force or a.solo) and not a.shots:
        ap.error("clips --force / --solo re-shoots (and pays for) every group: name them with --shots")
    _work_folder(a)
    if a.cmd in MULTI:
        return _many(a)
    if a.cmd == "listen":
        return _listen(a)
    if a.cmd == "clips":
        return _clips(a)
    p = Project(a.name)

    if a.cmd == "new":
        brief = {"direction": _text(a.direction), "aspect": a.aspect, "max_seconds": a.max_seconds,
                 "sample_video": str(Path(a.sample_video).resolve()) if a.sample_video else None,
                 "sample_script": _text(a.sample_script), "notes": _text(a.notes),
                 "assets": collect_assets(a.assets)}
        write(p.path("brief.json"), brief)
        print(f"project {p.dir} with {len(brief['assets'])} assets")
    elif a.cmd == "variant":
        src = Project(a.source)
        if p.dir.exists():
            raise SystemExit(f"{p.dir} already exists")
        if not src.path("script.json").exists():
            raise SystemExit(f"{src.name} has no script.json to make a variant of")
        brief = dict(src.brief, aspect=a.aspect, variant_of=src.name)
        if brief["aspect"] == src.brief["aspect"]:
            raise SystemExit(f"{src.name} is already {a.aspect}")
        write(p.path("brief.json"), brief)
        for part in ("analysis", "bgm"):
            if src.path(part).is_dir():
                shutil.copytree(src.path(part), p.path(part))
        for part in ("concepts.json", "concepts.md", "script.json", "script.md"):
            if src.path(part).exists():
                shutil.copy2(src.path(part), p.path(part))
        shutil.copy2(src.path("script.json"), p.path("source_script.json"))
        print(f"project {p.dir}: {a.aspect} variant of {src.name}")
        print("re-frame script.json for the new aspect by hand (framing fields only; docs/drama-script-spec.md, "
              "横竖版), then check and images")
    elif a.cmd == "analyze":
        print(json.dumps(creative.prepare_analysis(p), ensure_ascii=False, indent=1))

    elif a.cmd in ("note", "note-refs", "refs"):
        try:
            if a.cmd == "refs":
                listen.refs(p, a.files, everything=a.all)
            else:
                (listen.note if a.cmd == "note" else listen.note_refs)(p, listen.read_observations(a.observations))
        except (ValueError, FileNotFoundError) as error:
            raise SystemExit(f"error: {error}") from None

    elif a.cmd == "groups":
        for g in render.clip_groups(p.script()):
            total, spans = render.group_timing(g["shots"])
            print(f"{g['id']:8} {g['mode']:9} {total:2d}s  " + "  ".join(
                f"{x['id']} {a:g}-{b:g}" for x, (a, b) in zip(g["shots"], spans)))


if __name__ == "__main__":
    main()
