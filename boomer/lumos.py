"""Lumos / Legil web API (the same calls the Legil pages make): login refresh, uploads, Magi-2 video and GPT-Image-2.6 generations and results.

Authentication: the Feishu QR login leaves a long-lived `lumos_refresh_token` cookie; every process trades it for a
short-lived access token (`LumosBearer`, about 30 minutes) and trades again when a call is refused.
"""
from __future__ import annotations

import mimetypes
import threading
import time
from pathlib import Path

from boomer import credentials, net

BASE = "https://lumos.diandian.info"
SERVER = BASE + "/legil/server"
DONE = {"Succeeded", "Failed", "PartiallySucceeded", "Cancelled"}
_TOKEN = {"value": None, "expires": 0.0}
_LOCK = threading.Lock()


class LoginRequired(credentials.MissingCredential):
    pass


class GenerationFailed(RuntimeError):
    def __init__(self, generation: dict):
        message = generation.get("error_message") or generation.get("raw_error_message") or generation.get("status")
        super().__init__(f"generation {generation.get('generation_id')} {generation.get('status')}: {message}")
        self.generation = generation


def refresh(token: str | None = None) -> str:
    """Trade the stored refresh token for an access token."""
    token = token or credentials.lumos_refresh_token()
    try:
        value = net.json_call("POST", BASE + "/marauders-map/lumos-auth/refresh",
                              headers={"Cookie": f"lumos_refresh_token={token}"}, attempts=3)
    except net.HttpError as error:
        if error.status in (400, 401, 403):
            raise LoginRequired("the Lumos login expired or was revoked: run login again (Feishu QR code)") from None
        raise
    access = (value.get("data") or {}).get("lumos_access_token") if isinstance(value, dict) else None
    if not access:
        raise LoginRequired(f"Lumos refused the stored login ({value}); run login again")
    return access


def access_token(force: bool = False) -> str:
    with _LOCK:
        if force or not _TOKEN["value"] or time.time() > _TOKEN["expires"]:
            _TOKEN["value"] = refresh()
            _TOKEN["expires"] = time.time() + 20 * 60
        return _TOKEN["value"]


def call(method: str, path: str, value=None, *, form: tuple[bytes, str] | None = None, timeout: float = 60):
    """A Legil server call; returns `data` of a `{"code": 0, "data": ...}` reply."""
    url = path if path.startswith("http") else SERVER + path
    for attempt in range(2):
        headers = {"Authorization": "LumosBearer " + access_token(force=attempt > 0)}
        try:
            if form is not None:
                body, content_type = form
                _, payload, _ = net.request(method, url, body=body, headers={**headers, "Content-Type": content_type,
                                                                              "Accept": "application/json"}, timeout=timeout)
                reply = net.decode_json(payload)
            else:
                attempts = 1 if method == "POST" and path.startswith("/generations/") else 4
                reply = net.json_call(method, url, value, headers=headers, timeout=timeout, attempts=attempts)
        except net.HttpError as error:
            if error.status == 401 and attempt == 0:
                continue
            raise
        if isinstance(reply, dict) and reply.get("code") not in (0, None):
            raise RuntimeError(f"Lumos {path}: {reply.get('message') or reply.get('msg') or reply}")
        return reply.get("data") if isinstance(reply, dict) else reply
    raise LoginRequired("Lumos keeps refusing the login: run login again")


def user() -> dict:
    url = BASE + "/marauders-map/user"
    reply = net.json_call("GET", url, headers={"Authorization": "LumosBearer " + access_token()})
    return reply.get("data") or {}


def upload(path: Path, generation_type: str) -> dict:
    """Upload a local file the way the pages do: signed OSS PUT, then the upload callback."""
    path = Path(path)
    content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    ticket = call("POST", "/input-media-url", {"file_name": path.name, "generation_type": generation_type})
    data = path.read_bytes()
    net.request("PUT", ticket["media_url"], body=data,
                headers={"Content-Type": ticket.get("content_type") or content_type}, timeout=600, attempts=3)
    call("POST", "/upload-callback", form=net.multipart([("file_id", ticket["media_id"])]))
    signed = call("POST", "/output-media-url", {"media_id": ticket["media_id"]})
    return {"media_path": ticket["media_path"], "media_id": ticket["media_id"], "media_url": signed["media_url"],
            "reference_type": "BASE"}


MAGI_MODEL = "magi-2"
MAGI_ASPECTS = ("21:9", "16:9", "4:3", "1:1", "3:4", "9:16")
MAGI_SECONDS = (4, 30)           # slider range on the page, 1 s steps
MAGI_LIMITS = {"videos": 5, "images": 10, "video_mb": 190, "video_seconds": (2, 30), "audios": 5, "image_mb": 28, "audio_mb": 14, "audio_seconds": (2, 30), "prompt": 15000}


def _magi_options(prompt: str, *, duration: int, aspect_ratio: str, generate_audio: bool, enhance_prompt: bool) -> dict:
    if not MAGI_SECONDS[0] <= int(duration) <= MAGI_SECONDS[1]:
        raise ValueError(f"Magi-2 duration must be {MAGI_SECONDS[0]}-{MAGI_SECONDS[1]} s, got {duration}")
    if aspect_ratio not in MAGI_ASPECTS:
        raise ValueError(f"Magi-2 aspect ratio must be one of {MAGI_ASPECTS}, got {aspect_ratio}")
    if len(prompt) > MAGI_LIMITS["prompt"]:
        raise ValueError(f"Magi-2 prompt is limited to {MAGI_LIMITS['prompt']} characters")
    return {"prompt": prompt, "generate_audio": generate_audio, "enhance_prompt": enhance_prompt,
            "resolution": "1080p", "aspect_ratio": aspect_ratio, "duration": int(duration), "sample_count": 1,
            "model": MAGI_MODEL}


def submit_video_to_video(prompt: str, videos: list[dict], *, images: list[dict] = (), audios: list[dict] = (),
                          duration: int = 5, aspect_ratio: str = "16:9", generate_audio: bool = True,
                          enhance_prompt: bool = False) -> dict:
    """Magi-2 video to video (the 视频生视频 page): 1-5 reference videos (mp4/mov, at most 190 MB, 2-30 s in total),
    optional reference images and audios, prompt required; the output length is `duration`."""
    if not 1 <= len(videos) <= MAGI_LIMITS["videos"]:
        raise ValueError("Magi-2 video to video takes 1-5 reference videos")
    if not prompt:
        raise ValueError("Magi-2 video to video needs a prompt")
    body = {"reference_videos": [{**v, "reference_type": "BASE"} for v in videos]}
    if images:
        body["reference_images"] = [{**i, "reference_type": "BASE"} for i in images][:MAGI_LIMITS["images"]]
    if audios:
        body["reference_audios"] = list(audios)[:MAGI_LIMITS["audios"]]
    body.update(_magi_options(prompt, duration=duration, aspect_ratio=aspect_ratio, generate_audio=generate_audio,
                              enhance_prompt=enhance_prompt))
    return call("POST", "/generations/video-to-video", body, timeout=120)


def submit_image_to_video(prompt: str, images: list[dict], *, audios: list[dict] = (), duration: int = 5,
                          aspect_ratio: str = "16:9", generate_audio: bool = True, enhance_prompt: bool = False) -> dict:
    """Magi-2 image to video, 参考图片 mode: 1-10 reference images (+ up to 5 reference audios), prompt required."""
    if not 1 <= len(images) <= MAGI_LIMITS["images"]:
        raise ValueError("Magi-2 reference mode takes 1-10 images")
    if not prompt:
        raise ValueError("Magi-2 reference mode needs a prompt")
    body = {"generation_mode": "image", "reference_images": [{**i, "reference_type": "BASE"} for i in images]}
    if audios:
        body["reference_audios"] = list(audios)[:MAGI_LIMITS["audios"]]
    body.update(_magi_options(prompt, duration=duration, aspect_ratio=aspect_ratio, generate_audio=generate_audio,
                              enhance_prompt=enhance_prompt))
    return call("POST", "/generations/image-to-video", body, timeout=120)


def submit_frames_to_video(first: dict, last: dict | None = None, prompt: str = "", *, duration: int = 5,
                           aspect_ratio: str = "16:9", generate_audio: bool = True, enhance_prompt: bool = False) -> dict:
    """Magi-2 image to video, 首尾帧 mode: a first frame (BASE) and an optional last frame (LAST_FRAME); prompt optional."""
    images = [{**first, "reference_type": "BASE"}] + ([{**last, "reference_type": "LAST_FRAME"}] if last else [])
    body = {"generation_mode": "frames", "reference_images": images}
    body.update(_magi_options(prompt, duration=duration, aspect_ratio=aspect_ratio, generate_audio=generate_audio,
                              enhance_prompt=enhance_prompt))
    return call("POST", "/generations/image-to-video", body, timeout=120)


IMAGE_MODELS = ("gpt-image-2.6-flare", "gpt-image-2.6-sunburst")   # GPT-Image-2.6 Flare (page default) / Sunburst
IMAGE_ASPECTS = ("1:1", "2:3", "3:4", "4:5", "9:16", "16:9", "5:4", "4:3", "3:2", "adaptive")
IMAGE_RESOLUTIONS = ("1K", "2K", "4K")      # 4K is marked experimental; not sent with aspect "adaptive"
IMAGE_QUALITIES = ("low", "medium", "high", "xhigh", "max", "auto")
IMAGE_FORMATS = ("png", "jpeg", "webp")


def submit_image(prompt: str, images: list[dict] = (), *, model: str = IMAGE_MODELS[0], aspect_ratio: str = "1:1",
                 resolution: str = "1K", quality: str = "auto", output_format: str = "png", background: str = "auto",
                 compression: int = 100, sample_count: int = 1) -> dict:
    """GPT-Image-2.6: text to image without `images`, image to image with 1-16 reference images (at most 50 MB each).
    background: transparent/opaque/auto (no transparent for jpeg); compression only for jpeg/webp; 1-10 samples."""
    if model not in IMAGE_MODELS or aspect_ratio not in IMAGE_ASPECTS or resolution not in IMAGE_RESOLUTIONS \
            or quality not in IMAGE_QUALITIES or output_format not in IMAGE_FORMATS:
        raise ValueError("unsupported GPT-Image-2.6 option")
    if background not in ("auto", "opaque") + (() if output_format == "jpeg" else ("transparent",)):
        raise ValueError(f"background {background} is not available for {output_format}")
    if not 1 <= sample_count <= 10 or len(images) > 16 or not prompt or len(prompt) > 32000:
        raise ValueError("GPT-Image-2.6 takes a prompt (<=32000 chars), up to 16 images and 1-10 samples")
    body = {"prompt": prompt, "output_format": output_format, "aspect_ratio": aspect_ratio}
    if aspect_ratio != "adaptive":
        body["resolution"] = resolution
    body.update(quality=quality, background=background, sample_count=sample_count, model=model)
    if output_format != "png":
        body["output_compression"] = compression
    if images:
        body = {"reference_images": [{**i, "reference_type": "BASE"} for i in images], **body}
        return call("POST", "/generations/image-to-image", body, timeout=120)
    return call("POST", "/generations/text-to-image", body, timeout=120)


def generation(generation_id: str) -> dict:
    return call("GET", f"/generations/{generation_id}")


def wait(generation_id: str, *, timeout: float = 3600, poll: float = 10, on_poll=None) -> dict:
    """Poll until the generation finishes; raises GenerationFailed unless it succeeded."""
    deadline = time.monotonic() + timeout
    while True:
        value = generation(generation_id)
        if on_poll:
            on_poll(value)
        if value.get("status") in DONE:
            if value["status"] != "Succeeded" or not result_urls(value):
                raise GenerationFailed(value)
            return value
        if time.monotonic() > deadline:
            raise TimeoutError(f"generation {generation_id} still {value.get('status')} after {timeout / 60:.0f} min")
        time.sleep(poll)


def result_urls(value: dict) -> list[str]:
    results = ((value.get("generations") or {}).get("media_result")) or []
    return [row["media_url"] for row in results if row.get("media_url")]
