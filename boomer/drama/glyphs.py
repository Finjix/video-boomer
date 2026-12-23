"""Text the video model drew into a take: burned-in subtitles, captions, watermarks, signs.

A video model sometimes writes a line of dialogue across the bottom of the frame although the prompt forbids text. A
PP-OCRv3 text detector (OpenCV DNN, boomer.drama.faces.MODELS["text"]) finds text regions in the sampled frames; a
region found in at least two samples is reported. Detection only: what the text says is read by the reviewer on the
board. Measured on generated takes: a burned-in subtitle scores 0.99, sits low and centred, does not move by a pixel
while the scene moves, and is white (bright pixels: value ~245, saturation ~5). Window panes and tiles also score
0.9-0.99 but are blocky rather than a line of text, so they are left out. Costume prints and hair curlers sit on a
person (around a face or below it): such text is reported apart (`person`), as a lesser hint, since gibberish on a
sign right behind someone sits there too.
"""
from __future__ import annotations

import threading

from boomer.drama import faces

SURE = 0.9             # a text region at least this confident
MIN_HEIGHT = 0.03      # of the frame height: smaller text is not readable in the cut
LINE = 1.6             # a line of text is at least this many times longer than it is thick (window panes are not)
STILL = 4              # px: a subtitle's centre and baseline stay this close while the scene moves
_LOCAL = threading.local()


def _model(width: int, height: int):
    """Per thread and frame size; the network input is padded to a multiple of 32."""
    import cv2
    key = (width, height)
    cache = getattr(_LOCAL, "models", None)
    if cache is None:
        cache = _LOCAL.models = {}
    if key not in cache:
        faces._nets()                       # quiets OpenCV's DNN notes
        model = cv2.dnn_TextDetectionModel_DB(str(faces.model_path("text")))
        model.setBinaryThreshold(0.3)
        model.setPolygonThreshold(0.5)
        model.setMaxCandidates(200)
        model.setUnclipRatio(2.0)
        model.setInputParams(1.0 / 255.0, (-(-width // 32) * 32, -(-height // 32) * 32),
                             (122.67891434, 116.66876762, 104.00698793), True)
        cache[key] = model
    return cache[key]


def detect(image) -> list[dict]:
    """Text regions of a BGR frame: [{"box": [x, y, w, h], "score"}]."""
    import cv2
    h, w = image.shape[:2]
    padded = cv2.copyMakeBorder(image, 0, -(-h // 32) * 32 - h, 0, -(-w // 32) * 32 - w, cv2.BORDER_CONSTANT)
    boxes, scores = _model(w, h).detect(padded)
    out = []
    for b, score in zip(boxes, scores):
        xs, ys = [float(p[0]) for p in b], [float(p[1]) for p in b]
        out.append({"box": [int(min(xs)), int(min(ys)), int(max(xs) - min(xs)), int(max(ys) - min(ys))],
                    "score": round(float(score), 3)})
    return out


def _overlap(a, b) -> float:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    iw = max(0, min(ax + aw, bx + bw) - max(ax, bx))
    ih = max(0, min(ay + ah, by + bh) - max(ay, by))
    inter = iw * ih
    return inter / max(1, aw * ah + bw * bh - inter)


def subtitle_like(box, width: int, height: int) -> bool:
    """A wide line of text centred low in the frame, where a subtitle sits."""
    x, y, w, h = box
    return abs(x + w / 2 - width / 2) < 0.2 * width and y + h / 2 > 0.7 * height and w >= 1.8 * h


def on_person(box, people) -> bool:
    """Whether a text region sits on someone: around a face (hair, a hat) or on the body below it (a print)."""
    x, y, w, h = box
    cx, cy = x + w / 2, y + h / 2
    return any(fx - 1.6 * fw <= cx <= fx + 2.6 * fw and fy - 1.3 * fh <= cy <= fy + 7 * fh for fx, fy, fw, fh in people)


def white(image, box) -> bool:
    """Whether the brightest pixels of the region are near white, as subtitle text is."""
    import cv2
    import numpy as np
    x, y, w, h = box
    crop = image[max(0, y):y + h, max(0, x):x + w]
    if not crop.size:
        return False
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    value, saturation = hsv[:, :, 2].astype(float), hsv[:, :, 1].astype(float)
    bright = value >= np.percentile(value, 85)
    return value[bright].mean() >= 200 and saturation[bright].mean() <= 40


def scan(samples, people: dict | None = None) -> list[dict]:
    """Text found with SURE confidence in at least two samples at one place: [{"t", "until", "frame", "box", "score",
    "subtitle", "person"}]. A subtitle is a wide line, low and centred, and still or white. `people` = {sample
    index: [face boxes]}; `person` marks other text that sits on someone in at least half its samples."""
    people = people or {}
    tracks = []                              # [{"box", "hits": [(t, k, box, score, on a person, white)]}]
    for k, (t, image) in enumerate(samples):
        height, width = image.shape[:2]
        for f in detect(image):
            box = f["box"]
            if f["score"] < SURE or max(box[2], box[3]) < MIN_HEIGHT * height:
                continue
            hit = (t, k, box, f["score"], on_person(box, people.get(k, [])), white(image, box))
            track = next((tr for tr in tracks if _overlap(tr["box"], box) > 0.5), None)
            if track is None:
                tracks.append({"box": box, "hits": [hit], "size": (width, height)})
            else:
                track["hits"].append(hit)
                track["box"] = box
    out = []
    for tr in tracks:
        hits = tr["hits"]
        if len(hits) < 2:
            continue
        t, k, box, score, _, _ = max(hits, key=lambda hit: hit[3])
        centres = [b[0] + b[2] / 2 for _, _, b, *_ in hits]
        bottoms = [b[1] + b[3] for _, _, b, *_ in hits]
        still = max(centres) - min(centres) <= STILL and max(bottoms) - min(bottoms) <= STILL
        subtitle = subtitle_like(box, *tr["size"]) and (still or 2 * sum(h[5] for h in hits) >= len(hits))
        line = max(box[2], box[3]) >= LINE * min(box[2], box[3])
        if not subtitle and not line:
            continue
        out.append({"t": round(hits[0][0], 2), "until": round(hits[-1][0], 2), "frame": k, "box": box,
                    "score": score, "subtitle": subtitle,
                    "person": not subtitle and 2 * sum(h[4] for h in hits) >= len(hits)})
    return sorted(out, key=lambda x: x["t"])
