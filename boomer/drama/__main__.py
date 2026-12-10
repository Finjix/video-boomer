"""Drama-ad workflow stages (see .claude/skills/drama-ad/SKILL.md for the full procedure).

  python -m boomer.drama new NAME --direction D:/方向.txt [--sample-video v.mp4] [--sample-script s.txt]
                                  --assets D:/角色 [more dirs/files] --aspect 16:9 [--max-seconds 50] [--notes "..."]
  python -m boomer.drama variant SRC NAME --aspect 9:16   same film in the other aspect: copies brief, analysis,
                                 script and bgm/ from SRC; plates, keyframes, clips and cover are made anew
  python -m boomer.drama analyze NAME            Gemini: sample breakdown + asset descriptions
  python -m boomer.drama concepts NAME [--n 3] [--notes-file review/concepts.md]
  python -m boomer.drama script NAME --concept C2 [--notes-file review/pick.md]
  python -m boomer.drama revise NAME --notes-file review/script_v1.md
  python -m boomer.drama check NAME              mechanical checks + script.md table for review
  python -m boomer.drama plates|keyframes|clips|qa NAME [--shots S01 S02] [--force]
                                 clips: consecutive shots of a location are generated together (clip groups, <=30 s, <=8 shots);
                                 --shots regenerates the groups holding them, --solo those shots alone
  python -m boomer.drama groups NAME             list the clip groups and their timing
  python -m boomer.drama cover NAME [--force]
  python -m boomer.drama sheet NAME              keyframe grid (review/keyframes.jpg)
  python -m boomer.drama edl NAME                edit decision list from script + QA (+ review/edl_overrides.json)
  python -m boomer.drama final NAME              render final/<name>_16x9.mp4, then the review below
  python -m boomer.drama review NAME [--no-gemini]  2 fps frame sheets + pacing metrics + Gemini pass (review/final_review.md)
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

from boomer.drama import creative, edit, media, render, review
from boomer.drama.project import Project, collect_assets, write


def _text(path_or_text: str | None) -> str:
    if not path_or_text:
        return ""
    p = Path(path_or_text)
    return p.read_text(encoding="utf-8") if p.exists() else path_or_text


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    new = sub.add_parser("new"); new.add_argument("name")
    new.add_argument("--direction", required=True, help="file or text: outline / plan / direction")
    new.add_argument("--sample-video"); new.add_argument("--sample-script")
    new.add_argument("--assets", nargs="*", default=[]); new.add_argument("--aspect", choices=("16:9", "9:16"), default="16:9")
    new.add_argument("--max-seconds", type=int, default=50); new.add_argument("--notes")
    va = sub.add_parser("variant"); va.add_argument("source"); va.add_argument("name")
    va.add_argument("--aspect", choices=("16:9", "9:16"), required=True)
    for name in ("analyze", "check", "sheet", "edl", "groups"):
        sub.add_parser(name).add_argument("name")
    fi = sub.add_parser("final"); fi.add_argument("name"); fi.add_argument("--no-review", action="store_true")
    rw = sub.add_parser("review"); rw.add_argument("name"); rw.add_argument("--no-gemini", action="store_true")
    c = sub.add_parser("concepts"); c.add_argument("name"); c.add_argument("--n", type=int, default=3)
    c.add_argument("--notes-file")
    sc = sub.add_parser("script"); sc.add_argument("name"); sc.add_argument("--concept"); sc.add_argument("--notes-file")
    rv = sub.add_parser("revise"); rv.add_argument("name"); rv.add_argument("--notes-file", required=True)
    for name in ("plates", "keyframes", "clips", "qa"):
        g = sub.add_parser(name); g.add_argument("name"); g.add_argument("--shots", nargs="*"); g.add_argument("--force", action="store_true")
        g.add_argument("--workers", type=int, default=8)
        if name == "clips":
            g.add_argument("--solo", action="store_true", help="generate the --shots one by one, not with their clip group")
    cv = sub.add_parser("cover"); cv.add_argument("name"); cv.add_argument("--force", action="store_true")
    a = ap.parse_args()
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
        if src.path("script.json").exists():
            shutil.copy2(src.path("script.json"), p.path("source_script.json"))
        print(f"project {p.dir}: {a.aspect} variant of {src.name}; reframe the script, then plates onwards")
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
    elif a.cmd == "check":
        write(p.path("script.md"), creative.script_markdown(p.script()))
        problems = creative.check(p)
        print("ok" if not problems else "\n".join(problems))
    elif a.cmd in ("plates", "keyframes", "clips", "qa"):
        fn = getattr(render, a.cmd)
        results = fn(p, only=a.shots, force=a.force, workers=a.workers, **({"solo": a.solo} if a.cmd == "clips" else {}))
        failed = {k: str(v) for k, v in results.items() if isinstance(v, Exception)}
        print(json.dumps({"done": sorted(k for k in results if k not in failed), "failed": failed}, ensure_ascii=False, indent=1))
        if a.cmd == "qa":
            for f in sorted(p.path("clips").glob("*.qa.json")):
                q = json.loads(f.read_text(encoding="utf-8"))
                print(f.stem.split(".")[0], q.get("verdict"), q.get("severity"), [l.get("text") for l in q.get("lines", [])], q.get("issues"))
        if failed:
            raise SystemExit(3)
    elif a.cmd == "groups":
        for g in render.clip_groups(p.script()):
            total, spans = render.group_timing(g["shots"])
            print(f"{g['id']:8} {g['mode']:9} {total:2d}s  " + "  ".join(
                f"{x['id']} {a:g}-{b:g}" for x, (a, b) in zip(g["shots"], spans)))
    elif a.cmd == "cover":
        print(render.cover(p, force=a.force))
    elif a.cmd == "sheet":
        s = p.script()
        frames = [p.path("keyframes", f"{x['id']}.png") for x in s["shots"]]
        have = [f for f in frames if f.exists()]
        out = media.image_grid(have, p.path("review", "keyframes.jpg"), columns=5, width=420, labels=[f.stem for f in have])
        print(out)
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
        out = edit.render(p)
        info = media.probe(out)
        v = next(s for s in info["streams"] if s["codec_type"] == "video")
        print(f"{out}  {v['width']}x{v['height']} {v['r_frame_rate']} {float(info['format']['duration']):.2f}s "
              f"{int(info['format']['size']) / 1e6:.1f} MB")
        problems = edit.check_cuts(p, out)
        print("cuts: clean" if not problems else "cuts:\n  " + "\n  ".join(problems))
        speech = edit.check_speech_cuts(p)
        print("speech at cuts: clean" if not speech else "speech at cuts:\n  " + "\n  ".join(speech))
        if not a.no_review:
            review.run(p, out)
            print(p.path("review", "final_review.md").read_text(encoding="utf-8"))
    elif a.cmd == "review":
        review.run(p, ask_gemini=not a.no_gemini)
        print(p.path("review", "final_review.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    main()
