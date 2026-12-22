"""Offline workflow regression tests."""
import os

# The cut upscales clips 2x on the GPU; the synthetic test clips (and the `final` subprocesses) use an FFmpeg resize.
os.environ.setdefault("VIDEO_BOOMER_UPSCALE", "lanczos")
# The picture review's face and text detectors (downloaded models) run only in the test that asks for them.
os.environ.setdefault("VIDEO_BOOMER_VISION", "0")

# The delivery's slow x264 preset only makes the files smaller; the tests check frames, sound and timing.
os.environ.setdefault("VIDEO_BOOMER_X264_PRESET", "ultrafast")

# Tests patch sys.modules (a fake lumos_api); an extension module first imported inside such a patch is dropped when
# it ends and cannot be loaded a second time, so the ones the picture review needs are loaded here once.
import cv2  # noqa: E402,F401
import numpy  # noqa: E402,F401


def accept_all_images(p, s=None):
    """Stand in for `stills NAME` and `--ok` on every drawn reference image of the script (plates, masters,
    keyframes), layer by layer in the order they build on each other, so takes not about those images can be shot.
    Each gets a plain picture of its own colour and an accepted record of the current script. Returns the ids."""
    import zlib
    from PIL import Image
    from boomer.drama import render, stills
    from boomer.drama.project import write
    s = p.script() if s is None else s
    size = (720, 1280) if p.brief.get("aspect") == "9:16" else (1280, 720)
    ids = []
    for e in stills.entries(s):
        image = stills.path(p, e["id"])
        image.parent.mkdir(parents=True, exist_ok=True)
        tint = zlib.crc32(e["id"].encode())
        Image.new("RGB", size, (tint & 255, tint >> 8 & 255, tint >> 16 & 255)).save(image)
        write(stills._record_path(p, e["id"]), {"fingerprint": stills.fingerprint(p, s, e), "prompt": "",
                                                "refs": [], "content": render._content(image), "hints": [],
                                                "board": "", "ok": True})
        ids.append(e["id"])
    return ids
