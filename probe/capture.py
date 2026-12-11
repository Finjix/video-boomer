# -*- coding: utf-8 -*-
"""Open a Lumos video page with the stored login, record every Legil API call, and block generation submits.

Usage: capture.py <page-path> <out.json> [seconds]
The browser is visible: change settings in the page and click 生成; the submit body is recorded and aborted, so
no credits are spent. Also dumps JS bundle snippets mentioning the video models (magi, happywan).
"""
import json
import re
import sys
import time

sys.path.insert(0, __file__.rsplit("probe", 1)[0])
from lumos_api import credentials, lumos
from playwright.sync_api import sync_playwright

page_path, out = sys.argv[1], sys.argv[2]
seconds = float(sys.argv[3]) if len(sys.argv) > 3 else 120
calls, snippets = [], {}


def on_route(route):
    req = route.request
    calls.append({"blocked": True, "method": req.method, "url": req.url, "body": req.post_data})
    print("BLOCKED", req.method, req.url, (req.post_data or "")[:2000], flush=True)
    route.fulfill(status=200, content_type="application/json",
                  body=json.dumps({"code": 1, "message": "blocked by probe"}))


def on_response(resp):
    req = resp.request
    if "/legil/server" not in req.url and "marauders-map" not in req.url:
        if req.resource_type == "script":
            try:
                text = resp.text()
            except Exception:
                return
            for m in re.finditer(r"(?i)magi|happywan", text):
                snippets.setdefault(req.url, []).append(text[max(0, m.start() - 300):m.end() + 300])
        return
    try:
        body = resp.text()[:4000]
    except Exception:
        body = None
    calls.append({"method": req.method, "url": req.url, "status": resp.status, "request": req.post_data, "response": body})


with sync_playwright() as p:
    ctx = p.chromium.launch_persistent_context("", channel="msedge", headless="--headless" in sys.argv,
                                               viewport={"width": 1400, "height": 950})
    ctx.add_cookies([{"name": "lumos_refresh_token", "value": credentials.lumos_refresh_token(),
                      "url": lumos.BASE}])
    ctx.route(re.compile(r".*/legil/server/generations(/[\w-]+)+$"),
              lambda route: on_route(route) if route.request.method == "POST" else route.continue_())
    page = ctx.new_page()
    page.on("response", on_response)
    page.goto(lumos.BASE + page_path, wait_until="networkidle")
    deadline = time.time() + seconds
    while time.time() < deadline:
        page.wait_for_timeout(1000)
    json.dump({"calls": calls, "snippets": {k: v[:40] for k, v in snippets.items()}},
              open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    ctx.close()
print("saved", out, len(calls), "calls")
