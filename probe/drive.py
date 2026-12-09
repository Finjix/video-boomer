# -*- coding: utf-8 -*-
"""Drive a Lumos video page headlessly with the stored login and record the (blocked) submit body.

Usage: drive.py <page-path> <out-prefix> [--image a.png ...] [--frames first.png last.png] [--video v.mp4] [--duration N]
Uploads go through for real (they cost nothing); POST /generations/<kind> is answered locally, never sent.
"""
import argparse
import json
import re
import sys

sys.path.insert(0, __file__.rsplit("probe", 1)[0])
from lumos_api import credentials, lumos
from playwright.sync_api import sync_playwright

ap = argparse.ArgumentParser()
ap.add_argument("path"); ap.add_argument("out")
ap.add_argument("--image", nargs="*", default=[]); ap.add_argument("--frames", nargs=2)
ap.add_argument("--audio", nargs="*", default=[]); ap.add_argument("--video", nargs="*", default=[])
ap.add_argument("--prompt", default="一只橘猫在窗台上伸懒腰，阳光洒进房间")
ap.add_argument("--submit", default="创建视频")
ap.add_argument("--click", nargs="*", default=[], help="extra texts to click before submitting")
args = ap.parse_args()
blocked, calls = [], []


def on_route(route):
    req = route.request
    if req.method != "POST":
        return route.continue_()
    blocked.append({"url": req.url, "body": json.loads(req.post_data or "null")})
    route.fulfill(status=200, content_type="application/json", body=json.dumps({"code": 1, "message": "blocked by probe"}))


with sync_playwright() as p:
    ctx = p.chromium.launch_persistent_context("", channel="msedge", headless=True, viewport={"width": 1500, "height": 1100})
    ctx.add_cookies([{"name": "lumos_refresh_token", "value": credentials.lumos_refresh_token(), "url": lumos.BASE}])
    ctx.route(re.compile(r".*/legil/server/generations/[a-z-]+$"), on_route)
    page = ctx.new_page()
    page.on("request", lambda r: calls.append([r.method, r.url, r.post_data]) if "/legil/server" in r.url else None)
    page.goto(lumos.BASE + args.path, wait_until="networkidle")
    page.wait_for_timeout(1500)
    for text in args.click:
        page.get_by_text(text, exact=True).first.click()
        page.wait_for_timeout(800)
    inputs = page.locator("input[type=file]")
    print("file inputs:", [inputs.nth(i).get_attribute("accept") for i in range(inputs.count())], flush=True)

    def put(files, kind):
        for i in range(inputs.count()):
            accept = inputs.nth(i).get_attribute("accept") or ""
            if kind in accept:
                inputs.nth(i).set_input_files(files)
                page.wait_for_timeout(6000)
                return
        raise SystemExit(f"no file input for {kind}")

    if args.video: put(args.video, "video")
    if args.image: put(args.image, "image")
    if args.audio: put(args.audio, "audio")
    if args.frames:
        imgs = [i for i in range(inputs.count()) if "image" in (inputs.nth(i).get_attribute("accept") or "")]
        for idx, f in zip(imgs, args.frames):
            inputs.nth(idx).set_input_files(f); page.wait_for_timeout(6000)
    box = page.locator("[contenteditable=true], textarea").first
    box.click(); page.keyboard.type(args.prompt)
    page.wait_for_timeout(500)
    page.screenshot(path=args.out + ".png", full_page=True)
    page.get_by_role("button", name=re.compile(args.submit)).last.click()
    page.wait_for_timeout(3000)
    json.dump({"blocked": blocked, "calls": calls}, open(args.out + ".json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    ctx.close()
print(json.dumps(blocked, ensure_ascii=False, indent=1))
