"""Gemini-neon (via the Lumos winky gateway): the creative model of the drama-ad workflow.

generateContent with text, images and short videos inline; `thinkingLevel` high by default; JSON replies are parsed.
The service key is stored DPAPI-encrypted next to the Lumos login (`python -m boomer gemini-key <key>`), or read from
the GEMINI_NEON_KEY environment variable.
"""
from __future__ import annotations

import base64
import io
import json
import mimetypes
import os
import re
import time
from pathlib import Path

from lumos_api import credentials, net

BASE = os.environ.get("GEMINI_NEON_BASE", "https://lumos.diandian.info/winky/gemini/v1/models")
MODEL = os.environ.get("GEMINI_NEON_MODEL", "gemini-4-neon")
INLINE_LIMIT = 18 * 1024 * 1024        # keep a request comfortably under the gateway body limit


def key() -> str:
    value = os.environ.get("GEMINI_NEON_KEY") or credentials.get_secret("gemini_neon_key")
    if not value:
        raise credentials.MissingCredential("no Gemini-neon key: run `python -m boomer gemini-key <key>`")
    return value


def image_part(path: Path, max_side: int = 1536) -> dict:
    """An image as inline JPEG, shrunk so the longest side is at most `max_side`."""
    from PIL import Image
    with Image.open(path) as im:
        im = im.convert("RGB")
        im.thumbnail((max_side, max_side))
        buffer = io.BytesIO()
        im.save(buffer, "JPEG", quality=88)
    return {"inlineData": {"mimeType": "image/jpeg", "data": base64.b64encode(buffer.getvalue()).decode()}}


def file_part(path: Path) -> dict:
    """A video or audio file inline (callers shrink videos first; see media.proxy)."""
    data = Path(path).read_bytes()
    if len(data) > INLINE_LIMIT:
        raise ValueError(f"{path} is {len(data) / 1e6:.1f} MB; shrink it below {INLINE_LIMIT / 1e6:.0f} MB first")
    mime = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
    return {"inlineData": {"mimeType": mime, "data": base64.b64encode(data).decode()}}


def _as_parts(content) -> list[dict]:
    parts = []
    for item in content if isinstance(content, (list, tuple)) else [content]:
        if isinstance(item, dict):
            parts.append(item)
        elif isinstance(item, Path):
            kind = (mimetypes.guess_type(str(item))[0] or "").split("/")[0]
            parts.append(image_part(item) if kind == "image" else file_part(item))
        else:
            parts.append({"text": str(item)})
    return parts


def generate(content, *, system: str | None = None, thinking: str = "high", temperature: float | None = None,
             json_out: bool = False, model: str = MODEL, timeout: float = 600, attempts: int = 3):
    """One generateContent call. `content`: text / Path (image, video, audio) / raw part dicts, or a list of them.
    Returns the reply text, or the parsed JSON value when `json_out`."""
    body = {"contents": [{"role": "user", "parts": _as_parts(content)}],
            "generationConfig": {"thinkingConfig": {"thinkingLevel": thinking}}}
    if system:
        body["systemInstruction"] = {"parts": [{"text": system}]}
    if temperature is not None:
        body["generationConfig"]["temperature"] = temperature
    if json_out:
        body["generationConfig"]["responseMimeType"] = "application/json"
    url = f"{BASE}/{model}:generateContent"
    last = None
    for attempt in range(attempts):
        try:
            reply = net.json_call("POST", url, body, headers={"x-goog-api-key": key()}, timeout=timeout, attempts=2)
            text = reply_text(reply)
            return parse_json(text) if json_out else text
        except (net.HttpError, RuntimeError, ValueError) as error:
            last = error
            if isinstance(error, net.HttpError) and error.status in (400, 401, 403, 404):
                raise
            time.sleep(5 * (attempt + 1))
    raise RuntimeError(f"Gemini-neon failed after {attempts} attempts: {last}")


def reply_text(reply: dict) -> str:
    candidates = reply.get("candidates") or []
    if not candidates:
        raise RuntimeError(f"Gemini-neon returned no candidates: {json.dumps(reply, ensure_ascii=False)[:800]}")
    parts = (candidates[0].get("content") or {}).get("parts") or []
    text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
    if not text.strip():
        raise RuntimeError(f"Gemini-neon returned an empty answer (finishReason {candidates[0].get('finishReason')})")
    return text


def parse_json(text: str):
    """JSON from a reply, tolerating ```json fences and leading prose."""
    text = text.strip()
    fenced = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fenced:
        text = fenced.group(1).strip()
    try:
        return json.loads(text)
    except ValueError:
        start = min([i for i in (text.find("{"), text.find("[")) if i >= 0] or [0])
        end = max(text.rfind("}"), text.rfind("]")) + 1
        return json.loads(text[start:end])
