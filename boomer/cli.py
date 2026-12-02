"""video-boomer: Lumos login and Magi-2 video generation from the command line.

  python -m boomer login                       Feishu QR login (opens the QR image; scan with Feishu)
  python -m boomer auth                        show the stored login
  python -m boomer t2v  "prompt" [--audio a.mp3]
  python -m boomer i2v  "prompt" --image a.png [b.png ...] [--audio a.mp3]
  python -m boomer frames first.png [last.png] [--prompt "..."]
Common: --duration 4-30 --aspect 16:9 --no-audio --no-enhance --out DIR --no-wait
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from boomer import credentials, lumos, net


def _uploads(paths, kind):
    return [lumos.upload(Path(p), kind) for p in paths or []]


def _finish(args, submitted: dict) -> int:
    gid = submitted.get("generation_id") or submitted.get("id")
    print(json.dumps({"generation_id": gid, "status": submitted.get("status")}, ensure_ascii=False), flush=True)
    if args.no_wait or not gid:
        return 0
    started = time.monotonic()
    done = lumos.wait(gid, timeout=args.timeout, poll=10,
                      on_poll=lambda v: print(f"  {time.monotonic() - started:5.0f}s {v.get('status')}", flush=True))
    out = Path(args.out)
    for n, url in enumerate(lumos.result_urls(done), 1):
        path = net.download(url, out / f"{gid}-{n}.mp4", timeout=600)
        print(f"saved {path}", flush=True)
    return 0


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    login = sub.add_parser("login"); login.add_argument("--timeout", type=float, default=300)
    login.add_argument("--no-open", action="store_true")
    auth = sub.add_parser("auth"); auth.add_argument("--forget-login", action="store_true")
    status = sub.add_parser("status"); status.add_argument("generation_id")

    def generation(name):
        p = sub.add_parser(name)
        p.add_argument("--duration", type=int, default=5)
        p.add_argument("--aspect", default="16:9", choices=lumos.MAGI_ASPECTS)
        p.add_argument("--no-audio", action="store_true", help="do not generate audio")
        p.add_argument("--no-enhance", action="store_true", help="turn off prompt enhancement")
        p.add_argument("--out", default="output"); p.add_argument("--timeout", type=float, default=3600)
        p.add_argument("--no-wait", action="store_true")
        return p

    t2v = generation("t2v"); t2v.add_argument("prompt"); t2v.add_argument("--audio", nargs="*")
    i2v = generation("i2v"); i2v.add_argument("prompt"); i2v.add_argument("--image", nargs="+", required=True)
    i2v.add_argument("--audio", nargs="*")
    frames = generation("frames"); frames.add_argument("first"); frames.add_argument("last", nargs="?")
    frames.add_argument("--prompt", default="")
    args = parser.parse_args()
    try:
        if args.command == "login":
            from boomer import login as qr
            user = qr.run(timeout=args.timeout, open_image=not args.no_open)
            print(f"lumos: logged in as {user['name']} ({user['user_id']})")
            code = 0
        elif args.command == "auth":
            if args.forget_login:
                credentials.forget_lumos_login()
            user = lumos.user()
            print(f"lumos: logged in as {user.get('name')} ({user.get('user_id')})")
            code = 0
        elif args.command == "status":
            print(json.dumps(lumos.generation(args.generation_id), ensure_ascii=False, indent=1))
            code = 0
        else:
            common = dict(duration=args.duration, aspect_ratio=args.aspect, generate_audio=not args.no_audio,
                          enhance_prompt=not args.no_enhance)
            if args.command == "t2v":
                submitted = lumos.submit_text_to_video(args.prompt, audios=_uploads(args.audio, "text-to-video"), **common)
            elif args.command == "i2v":
                submitted = lumos.submit_image_to_video(args.prompt, _uploads(args.image, "image-to-video"),
                                                        audios=_uploads(args.audio, "image-to-video"), **common)
            else:
                first, *last = _uploads([args.first] + ([args.last] if args.last else []), "image-to-video")
                submitted = lumos.submit_frames_to_video(first, last[0] if last else None, args.prompt, **common)
            code = _finish(args, submitted)
    except credentials.MissingCredential as error:
        print(f"login needed: {error}", file=sys.stderr); code = 2
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr); code = 2
    except (RuntimeError, net.HttpError, TimeoutError) as error:
        print(f"service error: {error}", file=sys.stderr); code = 3
    raise SystemExit(code)
