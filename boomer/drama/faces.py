"""Who is in a take: faces found in its frames, matched against the cast's character sheets.

OpenCV's YuNet finds the faces and SFace embeds them (ONNX models from opencv_zoo, MIT / Apache-2.0, hash pinned and
downloaded on first use to %USERPROFILE%\\.cache\\video-boomer\\vision, or VIDEO_BOOMER_VISION_DIR). A sheet's faces (its three views and the
close-up) form that person's gallery; a face in a frame takes the cast member it is most similar to (cosine).
Measured on generated takes against their own sheets: the same person scores about 0.45-0.85, another cast member
under 0.40, a stranger under 0.30. The matches are hints for the reviewer (an extra person, a character twice in one
frame, a lead whose face changed, an extra who looks like a lead); the reviewer judges them on the frames.
"""
from __future__ import annotations

import hashlib
import os
import subprocess
import threading
import urllib.request
from pathlib import Path

from boomer.drama import media

MODELS = {
    "detector": ("face_detection_yunet_2023mar.onnx",
                 "https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx",
                 "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"),
    "recognizer": ("face_recognition_sface_2021dec.onnx",
                   "https://github.com/opencv/opencv_zoo/raw/main/models/face_recognition_sface/face_recognition_sface_2021dec.onnx",
                   "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79"),
    # PP-OCRv3 text detection (boomer.drama.glyphs): where the model drew text, not what it says
    "text": ("text_detection_cn_ppocrv3_2023may.onnx",
             "https://github.com/opencv/opencv_zoo/raw/main/models/text_detection_ppocr/text_detection_cn_ppocrv3_2023may.onnx",
             "03f550c6b406fda8bf54bd8327815f6c7e2edd98cea02348c93d879254366587"),
}
MATCH = 0.42          # at least this similar to a sheet (and MARGIN above the next person): that person
MARGIN = 0.05
STRANGER = 0.30       # under this to every sheet: nobody in the cast
SAME_SHEET = 0.40     # faces of one sheet at least this similar to its most typical face are the person's own
MIN_FACE = 48        # face height in px of a 720p frame; smaller faces are too blurred to judge
SAMPLE_FPS = 4
_LOCAL = threading.local()
_DOWNLOAD = threading.Lock()
_VERIFIED: set = set()
_FAILED: dict = {}        # kind -> why its model failed in this process (download, checksum): later calls fail at once


def _folder() -> Path:
    return Path(os.getenv("VIDEO_BOOMER_VISION_DIR", Path.home() / ".cache" / "video-boomer" / "vision"))


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def model_path(kind: str) -> Path:
    name, url, sha = MODELS[kind]
    path = _folder() / name
    with _DOWNLOAD:
        if path in _VERIFIED:
            return path
        if kind in _FAILED:
            raise RuntimeError(f"{name} could not be loaded earlier in this run: {_FAILED[kind]}")
        if not path.is_file():
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".download")
            try:
                with urllib.request.urlopen(url, timeout=120) as response:
                    tmp.write_bytes(response.read())
            except OSError as error:
                _FAILED[kind] = error
                raise RuntimeError(f"cannot download {name} ({error}); put it in {path.parent} by hand, or set "
                                   f"VIDEO_BOOMER_VISION=0 to review without face and text detection") from error
            tmp.replace(path)
        if _sha(path) != sha:
            _FAILED[kind] = f"unexpected checksum for {path}"
            raise ValueError(f"unexpected checksum for {path}; delete it to download again")
        _VERIFIED.add(path)
    return path


def _nets():
    """Per thread: OpenCV's networks must not be shared between threads."""
    if getattr(_LOCAL, "nets", None) is None:
        import cv2
        try:                            # OpenCV's DNN notes (e.g. on the compute target) are not ours to show
            cv2.utils.logging.setLogLevel(cv2.utils.logging.LOG_LEVEL_ERROR)
        except AttributeError:
            pass
        detector = cv2.FaceDetectorYN.create(str(model_path("detector")), "", (320, 320), 0.7, 0.3, 5000)
        recognizer = cv2.FaceRecognizerSF.create(str(model_path("recognizer")), "")
        _LOCAL.nets = detector, recognizer
    return _LOCAL.nets


def detect(image, min_face: int = MIN_FACE) -> list[dict]:
    """Faces of a BGR image: [{"box": [x, y, w, h], "score", "feature"}], largest first."""
    import numpy as np
    detector, recognizer = _nets()
    h, w = image.shape[:2]
    detector.setInputSize((w, h))
    _, found = detector.detect(image)
    out = []
    for f in found if found is not None else []:
        if f[3] < min_face:
            continue
        feature = recognizer.feature(recognizer.alignCrop(image, f)).flatten().astype(np.float32)
        out.append({"box": [int(round(v)) for v in f[:4]], "score": round(float(f[14]), 3),
                    "feature": feature / max(1e-6, float(np.linalg.norm(feature)))})
    return sorted(out, key=lambda x: -x["box"][3])


def read_image(path: Path):
    import cv2
    import numpy as np
    image = cv2.imdecode(np.fromfile(str(path), np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError(f"cannot read image {path}")
    return image


def gallery(sheets: dict[str, Path]) -> tuple[dict[str, list], list]:
    """({cast id: [face features]}, [printed faces]) from each character sheet. A sheet's own faces are its views and
    close-up; a sheet may also show printed faces (a T-shirt print, a poster, merchandise), which are kept apart so
    the same print on the costume in a take is not taken for a stranger."""
    own, prints = {}, []
    for who, path in sheets.items():
        found = [f["feature"] for f in detect(read_image(path), min_face=32)]
        if len(found) > 2:
            mean = [sum(float(a @ b) for b in found) / len(found) for a in found]
            anchor = found[max(range(len(found)), key=mean.__getitem__)]
            prints += [f for f in found if float(f @ anchor) < SAME_SHEET]
            found = [f for f in found if float(f @ anchor) >= SAME_SHEET]
        own[who] = found
    return own, prints


def frame_size(clip: Path) -> tuple[int, int]:
    """(width, height) the clip's frames are sampled at: a short side of at most 720 px, the size the face and text
    thresholds are set for. Every box found on a sample is in these coordinates."""
    v = next(s for s in media.probe(clip)["streams"] if s["codec_type"] == "video")
    w, h = int(v["width"]), int(v["height"])
    k = min(1.0, 720 / min(w, h))
    return round(w * k), round(h * k)


def frames(clip: Path, fps: float = SAMPLE_FPS):
    """(seconds, BGR frame at frame_size) of the clip at `fps`: the frame shown at each sample time (round=up, so
    sample k is the source frame at k/fps, not two frames later)."""
    import numpy as np
    w, h = frame_size(clip)
    raw = subprocess.run([media.FFMPEG, "-v", "error", "-i", str(clip), "-map", "0:v:0", "-vf",
                          f"setpts=PTS-STARTPTS,fps={fps}:round=up,scale={w}:{h}:flags=area", "-f", "rawvideo", "-pix_fmt",
                          "bgr24", "-"], capture_output=True).stdout
    n = len(raw) // (w * h * 3)
    video = np.frombuffer(raw, np.uint8, count=n * w * h * 3).reshape(n, h, w, 3)     # views, no copies
    return [(k / fps, video[k]) for k in range(n)]


def frames_between(clip: Path, start: float, end: float, fps: float):
    """(seconds, BGR frame at frame_size) of the clip from `start` to `end` at `fps`."""
    import numpy as np
    w, h = frame_size(clip)
    raw = subprocess.run([media.FFMPEG, "-v", "error", "-ss", f"{max(0.0, start):.3f}", "-t", f"{end - start:.3f}",
                          "-i", str(clip), "-map", "0:v:0", "-vf",
                          f"setpts=PTS-STARTPTS,fps={fps}:round=up,scale={w}:{h}:flags=area", "-f", "rawvideo", "-pix_fmt", "bgr24", "-"],
                         capture_output=True).stdout
    n = len(raw) // (w * h * 3)
    video = np.frombuffer(raw, np.uint8, count=n * w * h * 3).reshape(n, h, w, 3)
    return [(max(0.0, start) + k / fps, video[k]) for k in range(n)]


MOUTH_FPS = 12        # mouth movement is sampled this often while a line is spoken
MOUTH_FACE = 60       # px: a smaller face's mouth is too blurred to follow


def mouths(clip: Path, windows: list[tuple[float, float]], faces: dict[str, list], prints: list = ()) -> dict:
    """{cast id: [(seconds, mouth movement)]} inside the (start, end) windows: for every face recognised as someone
    in the cast, how much the region of its mouth (between the mouth corners, from below the nose to the chin,
    normalised grey at 32x20) changes from one sample to the next. A speaking mouth moves; a listening one hardly."""
    import cv2
    import numpy as np
    detector, recognizer = _nets()
    out: dict[str, list] = {}
    for a, b in windows:
        last: dict[str, tuple[float, object]] = {}
        for t, image in frames_between(clip, a, b, MOUTH_FPS):
            h, w = image.shape[:2]
            detector.setInputSize((w, h))
            _, found = detector.detect(image)
            for f in found if found is not None else []:
                if f[3] < MOUTH_FACE:
                    continue
                feature = recognizer.feature(recognizer.alignCrop(image, f)).flatten().astype(np.float32)
                feature /= max(1e-6, float(np.linalg.norm(feature)))
                who, sim, second = match(feature, faces)
                if not (who and sim >= MATCH and sim - second >= MARGIN):
                    continue
                (rx, ry), (lx, ly), (_, ny) = f[10:12], f[12:14], f[8:10]
                span = max(8.0, abs(lx - rx))
                x0, x1 = int(min(rx, lx) - 0.25 * span), int(max(rx, lx) + 0.25 * span)
                y0, y1 = int(ny + 0.3 * (min(ry, ly) - ny)), int(max(ry, ly) + 0.7 * span)
                crop = image[max(0, y0):max(0, y1), max(0, x0):max(0, x1)]
                if crop.size == 0:
                    continue
                grey = cv2.resize(cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY), (32, 20)).astype(np.float32)
                grey = (grey - grey.mean()) / (grey.std() + 1e-3)
                if who in last and t - last[who][0] < 1.5 / MOUTH_FPS:
                    out.setdefault(who, []).append((round(t, 3), float(np.abs(grey - last[who][1]).mean())))
                last[who] = (t, grey)
    return out


def match(feature, faces: dict[str, list]) -> tuple[str | None, float, float]:
    """(best cast id or None, its similarity, the next person's similarity)."""
    scores = sorted(((max((float(feature @ g) for g in gs), default=-1.0), who) for who, gs in faces.items() if gs),
                    reverse=True)
    if not scores:
        return None, -1.0, -1.0
    best, who = scores[0]
    second = scores[1][0] if len(scores) > 1 else -1.0
    return who, round(best, 3), round(second, 3)


def scan(samples, faces: dict[str, list], prints: list = ()) -> list[dict]:
    """Every face of the sampled (seconds, frame) pairs with its best match: {"t", "frame" (index), "box", "who",
    "near", "sim", "second", "print", "feature"}; `who` is None when the face is not clearly anyone in the cast
    (`near` is the closest), `print` marks a face like one printed on a sheet (a costume print, not a person)."""
    out = []
    for k, (t, image) in enumerate(samples):
        for f in detect(image):
            near, sim, second = match(f["feature"], faces)
            sure = near is not None and sim >= MATCH and sim - second >= MARGIN
            printed = not sure and any(float(f["feature"] @ q) >= SAME_SHEET for q in prints)
            out.append({"t": round(t, 2), "frame": k, "box": f["box"], "who": near if sure else None, "near": near,
                        "sim": sim, "second": second, "print": printed, "feature": f["feature"]})
    return out
