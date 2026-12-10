"""video-boomer: Lumos login, Magi-2 video and Codex image generation from the command line.

  python -m boomer login                       Feishu QR login (opens the QR image; scan with Feishu)
  python -m boomer auth                        show the stored login
  python -m boomer gemini-key KEY              store the Gemini key, used only for speech transcription (DPAPI-encrypted; --forget removes it)
  python -m boomer v2v  "prompt" --video v.mp4 [--image a.png] [--audio a.mp3]
  python -m boomer i2v  "prompt" --image a.png [b.png ...] [--audio a.mp3]
  python -m boomer frames first.png [last.png] [--prompt "..."]
  python -m boomer image "prompt" [--image ref.png ...] [--aspect 9:16]   (Codex image_gen, ChatGPT login)
Video: --duration 4-30 --aspect 16:9 --no-audio --enhance (prompt enhancement is off by default)
Video: --out DIR --no-wait; image: --out FILE.png or DIR (without --out: --data DIR or VIDEO_BOOMER_DATA, + /output)
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from lumos_api import credentials, lumos, net

from boomer import codex_image
from boomer.common import data_dir, use_data_dir


def _uploads(paths, kind):
    return [lumos.upload(Path(p), kind) for p in paths or []]


def _finish(args, submitted: dict, suffix: str = ".mp4") -> int:
    gid = submitted.get("generation_id") or submitted.get("id")
    print(json.dumps({"generation_id": gid, "status": submitted.get("status")}, ensure_ascii=False), flush=True)
    if args.no_wait or not gid:
        return 0
    started = time.monotonic()
    done = lumos.wait(gid, timeout=args.timeout, poll=10,
                      on_poll=lambda v: print(f"  {time.monotonic() - started:5.0f}s {v.get('status')}", flush=True))
    out = Path(args.out)
    for n, url in enumerate(lumos.result_urls(done), 1):
        path = net.download(url, out / f"{gid}-{n}{suffix}", timeout=600)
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
    gkey = sub.add_parser("gemini-key"); gkey.add_argument("key", nargs="?"); gkey.add_argument("--forget", action="store_true")

    def generation(name):
        p = sub.add_parser(name)
        p.add_argument("--duration", type=int, default=5)
        p.add_argument("--aspect", default="16:9", choices=lumos.MAGI_ASPECTS)
        p.add_argument("--no-audio", action="store_true", help="do not generate audio")
        p.add_argument("--enhance", action="store_true", help="turn on Lumos prompt enhancement (off by default)")
        p.add_argument("--out", help="download folder (default: DATA/output)"); p.add_argument("--data")
        p.add_argument("--timeout", type=float, default=3600)
        p.add_argument("--no-wait", action="store_true")
        return p

    v2v = generation("v2v"); v2v.add_argument("prompt"); v2v.add_argument("--video", nargs="+", required=True)
    v2v.add_argument("--image", nargs="*"); v2v.add_argument("--audio", nargs="*")
    image = sub.add_parser("image", help="Codex image_gen text/image to image")
    image.add_argument("prompt"); image.add_argument("--image", nargs="*")
    image.add_argument("--aspect", default="1:1", choices=codex_image.ASPECTS)
    image.add_argument("--out", help="FILE.png or folder (default: DATA/output)"); image.add_argument("--data")
    image.add_argument("--timeout", type=float, default=1200)
    i2v = generation("i2v"); i2v.add_argument("prompt"); i2v.add_argument("--image", nargs="+", required=True)
    i2v.add_argument("--audio", nargs="*")
    frames = generation("frames"); frames.add_argument("first"); frames.add_argument("last", nargs="?")
    frames.add_argument("--prompt", default="")
    args = parser.parse_args()
    if getattr(args, "data", None):
        use_data_dir(args.data)
    if hasattr(args, "out") and not args.out:
        args.out = str(data_dir() / "output")      # no fixed default: --out, --data or VIDEO_BOOMER_DATA
    try:
        if args.command == "login":
            from lumos_api import login as qr
            user = qr.run(timeout=args.timeout, open_image=not args.no_open)
            print(f"lumos: logged in as {user['name']} ({user['user_id']})")
            code = 0
        elif args.command == "auth":
            if args.forget_login:
                credentials.forget_lumos_login()
            user = lumos.user()
            print(f"lumos: logged in as {user.get('name')} ({user.get('user_id')})")
            code = 0
        elif args.command == "gemini-key":
            if args.forget:
                credentials.save_secret("gemini_neon_key", None)
                print("gemini key removed")
            elif args.key:
                credentials.save_secret("gemini_neon_key", args.key.strip())
                print("gemini key stored")
            else:
                print("gemini key:", "stored" if credentials.get_secret("gemini_neon_key") else "missing")
            code = 0
        elif args.command == "status":
            print(json.dumps(lumos.generation(args.generation_id), ensure_ascii=False, indent=1))
            code = 0
        elif args.command == "image":
            out = Path(args.out)
            if out.suffix.lower() != ".png":
                out = out / f"image-{time.strftime('%Y%m%d-%H%M%S')}.png"
            path = codex_image.generate(args.prompt, out, args.image, aspect=args.aspect, timeout=args.timeout,
                                        on_thread=lambda t: print(f"codex thread {t}", flush=True))
            print(f"saved {path}", flush=True)
            code = 0
        else:
            common = dict(duration=args.duration, aspect_ratio=args.aspect, generate_audio=not args.no_audio,
                          enhance_prompt=args.enhance)
            if args.command == "v2v":
                submitted = lumos.submit_video_to_video(args.prompt, _uploads(args.video, "video-to-video"),
                                                        images=_uploads(args.image, "video-to-video"),
                                                        audios=_uploads(args.audio, "video-to-video"), **common)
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
    except (RuntimeError, net.HttpError, TimeoutError, FileNotFoundError) as error:
        print(f"service error: {error}", file=sys.stderr); code = 3
    raise SystemExit(code)
