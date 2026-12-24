"""Drama-ad workflow. Give projects as paths, or use --data DIR / VIDEO_BOOMER_DATA.

  new NAME --direction TEXT_OR_FILE [--assets DIR ...] [--sample-video MP4] [--sample-script TEXT_OR_FILE]
      [--aspect 9:16|16:9] [--max-seconds 60] [--notes TEXT_OR_FILE]
  analyze NAME              sample sheets, audio for direct listening and asset paths
  check NAME...             check inputs, compare a batch's stories, write script.md (keeping changed script versions)
  variant SRC NAME --aspect 16:9    copy the story and music for reframing
  groups NAME               each take: length, shot timing, counts of sheets / diagrams / drawn images / relay frames, the
                            takes it waits for, how long the waiting chain is, takes that could merge, stale references
  stills NAME [--ids ID ...] [--force] | --ids ID --edit TEXT_OR_FILE | --ok ID ...
                            draw the reference images (Nano Banana 3): props, staging diagrams, plates, staging and
                            stage masters, keyframes,
                            each one image with a board and clues, once what it builds on is accepted; looked at and
                            accepted (--ok), it is what the takes of its shots get; --edit changes flaws and keeps the rest,
                            once per drawn image
  clips NAME... [--shots ID ...] [--force] [--solo] [--fresh] [--no-qa] [--workers N]
                            shoot by take, split and prepare each shot for listening and looking
  qa NAME... [--shots ID ...] [--force] [--workers N]   local audio, sheets, picture hints and subtitle timing drafts
  listen NAME... [--shots ID ...] [--force]  hear the takes with local ASR (Qwen3-ASR), beside the script
  listen NAME --sample | --final [--shots ID ...] | --range START END [--source final|sample|ID]
  look NAME... [--shots ID ...] [--force]    each take's checklist, picture hints and boards; faces, places and props
                            across shots (review/people.jpg, review/places.jpg)
  note NAME JSON_OR_FILE    record what was heard and seen (clips/<shot>.qa.json, clips/<shot>.look.json)
  pick NAME SHOT [N]        list the versions of a reshot shot with their verdicts, or put version N back as its clip;
                            with an image id (key-S01), the same for a redrawn reference image (N is also accepted)
  cover NAME...             preview the cover: a frame of the cut with the title (final/cover.jpg)
  edl NAME...               edit from dialogue timings and review/edl_overrides.json
  final NAME... [--rebuild] [--unreviewed] [--no-review]  render, then export review material
  review NAME...            sheets, pacing, story table, cut checks (review/cuts.jpg) and audio from the final MP4

`clips` runs every named project's takes from one queue in this process, all at once unless --workers caps the
generations; a take that continues from shots of another take (`continue_from`) waits for them. `final` rebuilds edl.json
when a clip, a listening or picture record, review/edl_overrides.json, the script or the music library changed,
and stops (leaving edl.json as it was) while a shot is still unheard or unseen. `review` and `listen --final` read final/edl.json, the EDL the MP4 was cut from.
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
from boomer.drama import creative, dialogue, edit, listen, look, media, render, review, stills, takes
from boomer.drama.project import MAX_SECONDS, Project, collect_assets, read, write

MULTI = ("check", "qa", "cover", "edl", "final", "review")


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


def _qa(a, p: Project, workers: int) -> bool:
    if a.shots:
        unknown = set(a.shots) - {x["id"] for x in p.script().get("shots", [])}
        if unknown:
            print(f"unknown shots: {', '.join(sorted(unknown))}")
            return False
    results = render.qa(p, only=a.shots, force=a.force, workers=workers)
    failed = {k: str(v) for k, v in results.items() if isinstance(v, Exception)}
    print(json.dumps({"done": sorted(k for k in results if k not in failed), "failed": failed}, ensure_ascii=False,
                     indent=1, default=str))
    return not failed


def _final(a, p: Project) -> bool:
    """Export the cut. A rebuilt EDL is planned in memory and written only when the export goes ahead."""
    exists = p.path("edl.json").exists()
    reasons = [] if a.rebuild or not exists else edit.stale_reasons(p, read(p.path("edl.json")))
    fresh = a.rebuild or bool(reasons) or not exists
    edl = edit.build_edl(p, save=False) if fresh else read(p.path("edl.json"))
    missing = edit.unreviewed(edl)
    if missing and not a.unreviewed:
        print(f"final: 还没审完：{'、'.join(missing)}。listen / look 之后用 note 记录；要先出一版草稿看，加 --unreviewed"
              + (f"（edl.json 未改：{'; '.join(reasons)}）" if reasons else ""))
        return False
    long = f"未加速的成片 {edit.natural_seconds(edl):.1f}s，超过 {p.max_seconds:g}s 上限" if edit.over_limit(p, edl) > 0 else ""
    if long and not a.unreviewed:
        print(f"final: {long}，不导出。在 review/edl_overrides.json 里剪短，或删减脚本内容；要先出一版草稿看，加 --unreviewed"
              + (f"（edl.json 未改：{'; '.join(reasons)}）" if reasons else ""))
        return False
    if long:
        print(f"warning: 草稿，{long}")
    if missing:
        print(f"warning: 草稿，未审：{'、'.join(missing)}")
    doubts = edit.subtitle_doubts(p, edl)
    if doubts:
        print("字幕和脚本不一样，导出前确认是演员真这么说，不是记错：\n  " + "\n  ".join(doubts))
    if fresh:
        write(p.path("edl.json"), edl)
        if reasons:
            print(f"edl.json rebuilt: {'; '.join(reasons)}")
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
    elif a.cmd == "qa":
        return _qa(a, p, workers)
    elif a.cmd == "cover":
        print(edit.cover(p))
    elif a.cmd == "edl":
        e = edit.build_edl(p)
        for problem in edit.check_speech_cuts(p, e):
            print("warning:", problem)
        for r in e["shots"]:
            print(f"{r['id']} {r['in']:.2f}-{r['out']:.2f} x{r.get('speed', 1.0):.2f} = {edit.span(r):.2f}s {r['music']:9} {r['qa']['status']} "
                  + " | ".join(x["text"] for x in r["subs"]))
        print(f"total {edit.total_seconds(e):.2f}s ({edit.natural_seconds(e):.2f}s before the speed-up, limit {p.max_seconds:g}s); bgm: " + ", ".join(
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
    for flag in ("force", "no_review", "rebuild", "unreviewed"):
        if getattr(a, flag, False):
            out.append("--" + flag.replace("_", "-"))
    if hasattr(a, "workers"):
        out += ["--workers", str(workers)]
    return out


def _clips(a) -> None:
    """Every named project's groups from one shared queue (render.clips_many), reported per project."""
    projects = [Project(d) for d in dict.fromkeys(Project(name).dir for name in a.names)]
    for p in projects:
        problems = creative.check(p)        # the script may have changed since `check`: never shoot from a bad one
        if problems:
            raise SystemExit(f"{p.name}: fix the script first (python -m boomer.drama check):\n  " + "\n  ".join(problems))
        unknown = set(a.shots or []) - {x["id"] for x in p.script().get("shots", [])}
        if unknown:
            raise SystemExit(f"{p.name}: unknown shots: {', '.join(sorted(unknown))}")
    results = render.clips_many(projects, only=a.shots, force=a.force, workers=a.workers, solo=a.solo,
                                check=not a.no_qa, fresh=a.fresh)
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


def _pick(p: Project, sid: str, n: int | None) -> None:
    """List a shot's versions (its current clip becomes one of them), or put version `n` back."""
    if sid not in {x["id"] for x in p.script().get("shots", [])}:
        raise SystemExit(f"error: unknown shot {sid}")
    try:
        if n is not None:
            takes.pick(p, sid, n)
        current = takes.keep(p, sid)
    except ValueError as error:
        raise SystemExit(f"error: {error}") from None
    if current is None:
        raise SystemExit(f"error: {sid} has no clip yet")
    for k, clip in takes.versions(p, sid).items():
        qa, seen = read(clip.with_suffix(".qa.json"), {}), read(clip.with_suffix(".look.json"), {})
        issues = [*(qa.get("audio_issues") or []), *(seen.get("picture_issues") or [])]
        print(f"{'*' if k == current else ' '} {sid} v{k}  {dialogue.status(qa)} · {look.status(seen)}"
              + (f"  {'；'.join(issues)}" if issues else "") + f"  {clip}")


def _pick_still(p: Project, sid: str, n: int | None) -> None:
    """List a reference image's versions, or put version `n` back and accept it."""
    try:
        if n is not None:
            stills.pick(p, sid, n)
        current = stills.keep(p, sid)
    except ValueError as error:
        raise SystemExit(f"error: {error}") from None
    if current is None:
        raise SystemExit(f"error: {sid} has no image yet")
    for k, image in stills.versions(p, sid).items():
        rec = read(image.with_suffix(".json"), {})
        notes = [*(f"局部编辑：{x}" for x in rec.get("edits", [])[-1:]), *rec.get("hints", [])]
        print(f"{'*' if k == current else ' '} {sid} v{k}  {'；'.join(notes) or '没有自动提示'}  {image}")
    if n is not None:
        print(f"{sid}: v{n} is used and accepted")


def _stills(a, p: Project) -> None:
    """Generate the reference images that can be drawn now (all at once) or accept looked-at ones."""
    s = p.script()
    known = [e["id"] for e in stills.entries(s)]
    try:
        if a.ok:
            for line in stills.accept(p, a.ok):
                print(line)
            return
        unknown = set(a.ids or []) - set(known)
        if unknown or not known:
            raise ValueError(f"unknown images: {', '.join(sorted(unknown))} (this script's: {', '.join(known)})"
                             if unknown else "nothing to draw: no location has a place and no shot a keyframe_prompt")
        problems = creative.check(p)
        if problems:
            raise SystemExit(f"{p.name}: fix the script first (python -m boomer.drama check):\n  " + "\n  ".join(problems))
        results = stills.edit(p, a.ids[0], _text(a.edit)) if a.edit else stills.generate(p, a.ids, force=a.force)
    except ValueError as error:
        raise SystemExit(f"error: {error}") from None
    s = p.script()
    by_id = {e["id"]: e for e in stills.entries(s)}
    waiting = {k: str(v) for k, v in results.items() if isinstance(v, stills.NotReady)}
    failed = {k: str(v) for k, v in results.items() if isinstance(v, Exception) and k not in waiting}
    for sid, rec in results.items():
        if isinstance(rec, Exception):
            continue
        ready, _ = stills.status(p, s, by_id[sid])
        print(f"{sid}: board {rec['board']}")
        print(f"  {stills.path(p, sid)}  {'；'.join(rec['hints']) or '没有自动提示'}" + ("（已认可）" if ready else ""))
        if not ready:
            local = "这张已经改过，不能再改" if len(rec.get("edits", [])) >= stills.MAX_EDITS else \
                f"局部问题用 stills {p.name} --ids {sid} --edit \"改什么\"，只能改一次，要改的一次写全"
            print(f"  看对照图和原图：能用就 stills {p.name} --ok {sid}；{local}；"
                  f"整体不对就改脚本里它来自的文字再生成，或加 --force 重新生成")
    for sid, why in waiting.items():
        print(f"{sid}: 还不能生成：{why}")
    if p.path("review", "stills.jpg").exists():
        print(f"all images side by side: {p.path('review', 'stills.jpg')}")
    if failed:
        print(json.dumps({"failed": failed}, ensure_ascii=False, indent=1))
        raise SystemExit(3)


def _look(a) -> None:
    try:
        for name in a.names:
            p = Project(name)
            if len(a.names) > 1:
                print(f"\n======== {p.name} ========", flush=True)
            look.run(p, a.shots, force=a.force)
    except (ValueError, OSError, RuntimeError) as error:
        raise SystemExit(f"error: {error}") from None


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
    if a.cmd in ("check", "cover"):
        ok = True
        for folder in projects:
            print(f"\n======== {folder.name} ========", flush=True)
            try:
                ok = _one(a, Project(folder), 1) and ok
            except Exception:
                traceback.print_exc()
                ok = False
        if a.cmd == "check" and ok:
            films = [Project(folder) for folder in projects]
            named = {p.name for p in films}
            films = [p for p in films if p.brief.get("variant_of") not in named]       # a variant is the same film
            if len(films) > 1:
                print("\n======== 这一批放在一起看 ========")
                for line in creative.batch_notes([(p.name, p.script()) for p in films]):
                    print(" ", line)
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
    new.add_argument("--assets", nargs="*", default=[]); new.add_argument("--aspect", choices=("9:16", "16:9"), default="9:16")
    new.add_argument("--max-seconds", type=int, default=MAX_SECONDS, help=f"at most {MAX_SECONDS}"); new.add_argument("--notes")
    va = add("variant"); va.add_argument("source"); va.add_argument("name")
    va.add_argument("--aspect", choices=("16:9", "9:16"), required=True)
    for name in ("analyze", "groups"):
        add(name).add_argument("name")
    st = add("stills"); st.add_argument("name"); st.add_argument("--ids", nargs="+", help="only these images (prop-sled, plate-L1, master-L1, master-L1@S07, key-S01)")
    st.add_argument("--force", action="store_true", help="draw the image again even if it matches the script")
    st.add_argument("--edit", metavar="TEXT_OR_FILE", help="change only this in the image named with --ids, keep the rest; once per drawn image")
    st.add_argument("--ok", nargs="+", metavar="ID", help="the image was looked at and is good enough for its takes")
    for name in ("check", "cover", "edl"):
        add(name).add_argument("names", nargs="+")
    fi = add("final")
    fi.add_argument("names", nargs="+")
    fi.add_argument("--no-review", action="store_true", help="skip local review material")
    fi.add_argument("--rebuild", action="store_true", help="rebuild an existing edl.json from current clips and timings")
    fi.add_argument("--unreviewed", action="store_true",
                    help="export a draft: some shots not listened to or looked at yet, or the cut over the length limit")
    add("review").add_argument("names", nargs="+")
    for name in ("clips", "qa", "look"):
        g = add(name); g.add_argument("names", nargs="+"); g.add_argument("--shots", nargs="+")
        g.add_argument("--force", action="store_true")
        if name == "clips":
            g.add_argument("--workers", type=int, default=0,
                           help="generations at once across all the named projects (default 0: every take at once)")
            g.add_argument("--solo", action="store_true", help="generate the --shots one by one, not with their clip group")
            g.add_argument("--fresh", action="store_true",
                           help="a reshoot is not given the old clip's opening (when the fault is in it: a wrong face, "
                                "costume or staging from the start)")
            g.add_argument("--no-qa", action="store_true", help="do not prepare the new clips for review")
        elif name == "qa":
            g.add_argument("--workers", type=int, default=6, help="parallel jobs, shared by all the named projects")
    li = add("listen"); li.add_argument("names", nargs="+"); li.add_argument("--shots", nargs="+")
    li.add_argument("--force", action="store_true", help="transcribe again even if this take was heard")
    li.add_argument("--sample", action="store_true", help="the sample video's sound")
    li.add_argument("--final", action="store_true", help="each shot of the exported mix, beside its subtitles")
    li.add_argument("--range", nargs=2, type=float, metavar=("START", "END"), help="a stretch, in seconds")
    li.add_argument("--source", default="final", help="for --range: final (timeline), sample or a shot id")
    pk = add("pick"); pk.add_argument("name"); pk.add_argument("shot", help="a shot, or a reference image (key-S01)")
    pk.add_argument("version", nargs="?", type=int, help="put this version back (default: list them)")
    g = add("note"); g.add_argument("name"); g.add_argument("observations", help="JSON text or a .json file")
    a = ap.parse_args()
    if a.cmd == "new" and not 0 < a.max_seconds <= MAX_SECONDS:
        ap.error(f"--max-seconds goes up to {MAX_SECONDS}")
    if a.cmd == "clips" and a.fresh and not a.shots:
        ap.error("clips --fresh is for a reshoot: name the --shots")
    if a.cmd == "clips" and (a.force or a.solo) and not a.shots:
        ap.error("clips --force / --solo re-shoots (and pays for) every group: name them with --shots")
    if a.cmd == "stills" and a.ok and (a.ids or a.force or a.edit):
        ap.error("stills --ok accepts images already drawn: run it without --ids / --force / --edit")
    if a.cmd == "stills" and a.edit is not None and (len(a.ids or []) != 1 or a.force or not a.edit.strip()):
        ap.error("stills --edit changes one image: say what to change, name it with --ids, without --force")
    if a.cmd == "stills" and a.force and not a.ids:
        ap.error("stills --force draws (and pays for) every image again: name them with --ids")
    _work_folder(a)
    if a.cmd in MULTI:
        return _many(a)
    if a.cmd == "listen":
        return _listen(a)
    if a.cmd == "look":
        return _look(a)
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
        for part in ("concepts.md", "script.json", "script.md"):
            if src.path(part).exists():
                shutil.copy2(src.path(part), p.path(part))
        shutil.copy2(src.path("script.json"), p.path("source_script.json"))
        props = stills.copy_props(src, p)
        if props:
            print(f"kept the prop pictures: {', '.join(props)}")
        print(f"project {p.dir}: {a.aspect} variant of {src.name}")
        print("re-frame script.json for the new aspect by hand (framing fields only; docs/drama-script-spec.md, "
              "横竖版), then check, stills (the reference images are drawn again for this aspect) and clips")
    elif a.cmd == "analyze":
        print(json.dumps(creative.prepare_analysis(p), ensure_ascii=False, indent=1))
    elif a.cmd == "stills":
        _stills(a, p)

    elif a.cmd == "pick":
        s = p.script()
        image = a.shot not in {x["id"] for x in s.get("shots", [])} and a.shot in {e["id"] for e in stills.entries(s)}
        (_pick_still if image else _pick)(p, a.shot, a.version)

    elif a.cmd == "note":
        try:
            listen.note(p, listen.read_observations(a.observations))
        except (ValueError, FileNotFoundError) as error:
            raise SystemExit(f"error: {error}") from None

    elif a.cmd == "groups":
        s = p.script()
        takes = render.clip_groups(s)
        for g in takes:
            total, spans = render.group_timing(g["shots"])
            images = render.reference_images(p, s, g["shots"])
            kinds = {k: sum(i["kind"] == k for i in images) for k in ("sheet", "still", "prop", "relay")}
            diagrams = sum(i.get("drawn") == "diagram" for i in images)
            waits = render.waits_for(s, takes, g)
            unready = [st["id"] for st in stills.for_shots(s, g["shots"]) if not stills.status(p, s, st)[0]]
            print(f"{g['id']:8} {total:2d}s  " + "  ".join(f"{x['id']} {a:g}-{b:g}" for x, (a, b) in zip(g["shots"], spans))
                  + f"  | 定妆照 {kinds['sheet']} 站位图 {diagrams} 参考图 {kinds['still'] - diagrams} 接力帧 {kinds['relay']}"
                  + (f" | 等 {', '.join(waits)}" if waits else "")
                  + (f" | 参考图还不能用 {', '.join(unready)}（不拍）" if unready else ""))
        for note in render.plan_notes(s, takes):
            print("note:", note)
        for note in render.stale(p, s):
            print("warning:", note)


if __name__ == "__main__":
    main()
