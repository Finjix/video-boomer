"""Drama-ad workflow stages (see .claude/skills/drama-ad/SKILL.md for the full procedure).

  python -m boomer.drama new NAME --direction D:/方向.txt [--sample-video v.mp4] [--sample-script s.txt]
                                  --assets D:/角色 [more dirs/files] --aspect 16:9 [--max-seconds 60] [--notes "..."]
  python -m boomer.drama variant SRC NAME --aspect 9:16   the same film in the other aspect: copies brief, analysis,
                                 script and bgm/ from SRC, then Gemini re-frames it (reframe); --no-reframe to do it by hand
  python -m boomer.drama reframe NAME [--notes-file f.md]  re-stage a variant's framing fields only (story untouched)
  python -m boomer.drama analyze NAME            Gemini: sample breakdown + asset descriptions
  python -m boomer.drama concepts NAME [--n 3] [--notes-file review/concepts.md]
  python -m boomer.drama script NAME --concept C2 [--notes-file review/pick.md]
  python -m boomer.drama revise NAME --notes-file review/script_v1.md
  python -m boomer.drama check NAME...           mechanical checks + script.md table for review
  python -m boomer.drama images NAME...          every missing plate, keyframe and the cover, then review/keyframes.jpg
  python -m boomer.drama plates|keyframes|clips|qa NAME... [--shots S01 S02] [--force] [--workers 8]
                                 clips: consecutive shots of a location are generated together (clip groups, <=30 s, any number of shots);
                                 --shots regenerates the groups holding them, --solo those shots alone; QA runs as each
                                 group lands (--no-qa to skip)
  python -m boomer.drama groups NAME             list the clip groups and their timing
  python -m boomer.drama cover NAME... [--force]
  python -m boomer.drama sheet NAME...           plates + keyframes + cover on one sheet (review/keyframes.jpg)
  python -m boomer.drama edl NAME...             edit decision list from script + QA (+ review/edl_overrides.json)
  python -m boomer.drama final NAME...           render final/<name>_16x9.mp4, then the review below
  python -m boomer.drama review NAME... [--no-gemini]  2 fps frame sheets + pacing metrics + per-shot listening + Gemini pass

Every command takes --data DIR, this job's work folder (projects are DIR/NAME). There is no fixed default: name
it each time, or give the projects as full paths (D:/folder/NAME), whose folder is then used.

NAME... takes several projects (e.g. a film and its other-aspect variant, or a batch): they run side by side, and the
generation commands share one --workers budget between them.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import math
import os
import shutil
import sys
import traceback
from pathlib import Path

from boomer.common import DATA_ENV, data_dir, use_data_dir
from boomer.drama import creative, edit, media, render, review
from boomer.drama.project import Project, collect_assets, write

MULTI = ("check", "images", "plates", "keyframes", "clips", "qa", "cover", "sheet", "edl", "final", "review")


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
    return p.read_text(encoding="utf-8") if p.exists() else path_or_text


def _print_check(p: Project) -> None:
    write(p.path("script.md"), creative.script_markdown(p.script()))
    problems = creative.check(p)
    print("CHECK:", "ok" if not problems else "\n  " + "\n  ".join(problems))


def _generate(a, p: Project, workers: int) -> bool:
    """plates/keyframes/clips/qa/images/cover for one project; prints its results; True when all succeeded."""
    if a.cmd == "cover":
        print(render.cover(p, force=a.force))
        return True
    if a.cmd == "images":
        results = render.images(p, workers=workers)
    else:
        extra = {"solo": a.solo, "check": not a.no_qa} if a.cmd == "clips" else {}
        results = getattr(render, a.cmd)(p, only=a.shots, force=a.force, workers=workers, **extra)
    failed = {k: str(v) for k, v in results.items() if isinstance(v, Exception)}
    print(json.dumps({"done": sorted(k for k in results if k not in failed), "failed": failed}, ensure_ascii=False,
                     indent=1, default=str))
    if a.cmd in ("qa", "clips"):
        for f in sorted(p.path("clips").glob("*.qa.json")):
            q = json.loads(f.read_text(encoding="utf-8"))
            print(f.stem.split(".")[0], q.get("verdict"), q.get("severity"), [l.get("text") for l in q.get("lines", [])],
                  q.get("issues"))
    if a.cmd == "images" and "sheet" in results and not isinstance(results["sheet"], Exception):
        print("sheet:", results["sheet"])
    return not failed


def _final(a, p: Project) -> bool:
    out = edit.render(p)
    info = media.probe(out)
    v = next(s for s in info["streams"] if s["codec_type"] == "video")
    print(f"{out}  {v['width']}x{v['height']} {v['r_frame_rate']} {float(info['format']['duration']):.2f}s "
          f"{int(info['format']['size']) / 1e6:.1f} MB")
    if a.no_review:
        cuts, speech = edit.check_cuts(p, out), edit.check_speech_cuts(p)
    else:
        r = review.run(p, out)
        cuts, speech = r["cuts"], r["speech_cuts"]
        print(p.path("review", "final_review.md").read_text(encoding="utf-8"))
    print("cuts: clean" if not cuts else "cuts:\n  " + "\n  ".join(cuts))
    print("speech at cuts: clean" if not speech else "speech at cuts:\n  " + "\n  ".join(speech))
    return True


def _one(a, p: Project, workers: int) -> bool:
    """One project's run of a MULTI command."""
    if a.cmd == "check":
        _print_check(p)
    elif a.cmd in ("plates", "keyframes", "clips", "qa", "images", "cover"):
        return _generate(a, p, workers)
    elif a.cmd == "sheet":
        print(render.contact_sheet(p))
    elif a.cmd == "edl":
        e = edit.build_edl(p)
        for problem in edit.check_speech_cuts(p, e):
            print("warning:", problem)
        for r in e["shots"]:
            print(f"{r['id']} {r['in']:.2f}-{r['out']:.2f} x{r.get('speed', 1.0):.2f} = {edit.span(r):.2f}s {r['music']:9} "
                  + " | ".join(x["text"] for x in r["subs"]))
        print(f"total {edit.total_seconds(e):.2f}s; bgm: " + ", ".join(
            f"{b['mood']}:{b.get('track')}@{b['start']:.1f}-{b['end']:.1f}" for b in e["bgm"]))
    elif a.cmd == "final":
        return _final(a, p)
    elif a.cmd == "review":
        review.run(p, ask_gemini=not a.no_gemini)
        print(p.path("review", "final_review.md").read_text(encoding="utf-8"))
    return True


def _options(a, workers: int) -> list[str]:
    """The command's options for one project of a multi-project run (its share of --workers)."""
    out = []
    if getattr(a, "shots", None):
        out += ["--shots", *a.shots]
    for flag in ("force", "solo", "no_qa", "no_review", "no_gemini"):
        if getattr(a, flag, False):
            out.append("--" + flag.replace("_", "-"))
    if hasattr(a, "workers"):
        out += ["--workers", str(workers)]
    return out


def _many(a) -> None:
    """A MULTI command over one or more projects. Quick commands (check, sheet, edl) run one after another; the others
    run side by side, one child process per project with its output lines prefixed [NAME], and the generation
    commands split --workers between them."""
    workers = max(1, math.ceil(getattr(a, "workers", 8) / len(a.names)))
    if len(a.names) == 1:
        ok = _one(a, Project(a.names[0]), workers)
    elif a.cmd in ("check", "sheet", "edl"):
        ok = True
        for name in a.names:
            print(f"\n======== {name} ========", flush=True)
            try:
                ok = _one(a, Project(name), workers) and ok
            except Exception:
                traceback.print_exc()
                ok = False
    else:
        import subprocess
        import threading
        lock = threading.Lock()
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
        procs = {name: subprocess.Popen([sys.executable, "-m", "boomer.drama", a.cmd, str(Project(name).dir),
                                         *_options(a, workers)],
                                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env, encoding="utf-8",
                                        errors="replace", cwd=Path(__file__).resolve().parents[2])
                 for name in a.names}

        def relay(name: str, proc) -> int:
            for line in proc.stdout:
                with lock:
                    print(f"[{name}] {line}", end="", flush=True)
            return proc.wait()
        with cf.ThreadPoolExecutor(max_workers=len(procs)) as pool:
            codes = dict(zip(procs, pool.map(relay, procs, procs.values())))
        failed = [n for n, c in codes.items() if c]
        print("all done" if not failed else f"failed: {', '.join(failed)}", flush=True)
        ok = not failed
    if not ok:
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
    va.add_argument("--no-reframe", action="store_true", help="copy only; re-frame the script by hand")
    rf = add("reframe"); rf.add_argument("name"); rf.add_argument("--notes-file")
    for name in ("analyze", "groups"):
        add(name).add_argument("name")
    for name in ("check", "sheet", "edl"):
        add(name).add_argument("names", nargs="+")
    fi = add("final"); fi.add_argument("names", nargs="+"); fi.add_argument("--no-review", action="store_true")
    rw = add("review"); rw.add_argument("names", nargs="+"); rw.add_argument("--no-gemini", action="store_true")
    c = add("concepts"); c.add_argument("name"); c.add_argument("--n", type=int, default=3)
    c.add_argument("--notes-file")
    sc = add("script"); sc.add_argument("name"); sc.add_argument("--concept"); sc.add_argument("--notes-file")
    rv = add("revise"); rv.add_argument("name"); rv.add_argument("--notes-file", required=True)
    for name in ("plates", "keyframes", "clips", "qa"):
        g = add(name); g.add_argument("names", nargs="+"); g.add_argument("--shots", nargs="*")
        g.add_argument("--force", action="store_true")
        g.add_argument("--workers", type=int, default=8, help="parallel jobs, shared by all the named projects")
        if name == "clips":
            g.add_argument("--solo", action="store_true", help="generate the --shots one by one, not with their clip group")
            g.add_argument("--no-qa", action="store_true", help="do not run QA on the new clips")
    im = add("images"); im.add_argument("names", nargs="+"); im.add_argument("--workers", type=int, default=8)
    cv = add("cover"); cv.add_argument("names", nargs="+"); cv.add_argument("--force", action="store_true")
    a = ap.parse_args()
    _work_folder(a)
    if a.cmd in MULTI:
        return _many(a)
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
        if a.no_reframe:
            print("re-frame the script by hand (framing fields only), then check and images")
        else:
            creative.reframe(p)
            _print_check(p)
    elif a.cmd == "reframe":
        creative.reframe(p, _text(a.notes_file))
        _print_check(p)
    elif a.cmd == "analyze":
        r = creative.analyze(p)
        print(json.dumps({k: (len(v.get("assets", [])) if k == "assets" else list(v)) for k, v in r.items()}, ensure_ascii=False))
    elif a.cmd == "concepts":
        creative.concepts(p, a.n, _text(a.notes_file))
        print(p.path("concepts.md").read_text(encoding="utf-8"))
    elif a.cmd in ("script", "revise"):
        if a.cmd == "script":
            creative.script(p, a.concept, _text(a.notes_file))
        else:
            creative.revise(p, _text(a.notes_file))
        write(p.path("script.md"), creative.script_markdown(p.script()))
        print(p.path("script.md").read_text(encoding="utf-8"))
        problems = creative.check(p)
        print("\nCHECK:", "ok" if not problems else "\n  " + "\n  ".join(problems))
    elif a.cmd == "groups":
        for g in render.clip_groups(p.script()):
            total, spans = render.group_timing(g["shots"])
            print(f"{g['id']:8} {g['mode']:9} {total:2d}s  " + "  ".join(
                f"{x['id']} {a:g}-{b:g}" for x, (a, b) in zip(g["shots"], spans)))


if __name__ == "__main__":
    main()
