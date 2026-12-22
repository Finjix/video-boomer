"""x2 super-resolution of generated clips before the 2K cut: Real-ESRGAN x2plus on the local NVIDIA GPU.

Seedance 2.6 renders 720p (1280x720 / 720x1280). The cut upscales just the frames each shot uses (with a short
handle on both sides) 2x to 2560x1440 / 1440x2560, cached as clips/x2/<row>.mp4 with a note of the source's content
hash and frame range: a rebuilt cut whose trim stays inside that range reuses it, a trim that reaches past it
upscales only the frames it adds (joined to the cached ones), a reshot clip starts over. A segment's edges are kept
off Seedance's padding copies, so a join never lands on one. Frames keep the source's timing; the sound is mixed
from the source clip, so the segment has none.

The network (RRDBNet, BSD-3 Real-ESRGAN) is written out here and its weights are hash pinned, so neither basicsr nor
realesrgan has to be installed; CUDA PyTorch is required. VIDEO_BOOMER_UPSCALE=lanczos swaps in an FFmpeg resize for
the synthetic test media (never for a delivery).
"""
from __future__ import annotations

import hashlib
import os
import queue
import re
import subprocess
import threading
import time
import urllib.request
from contextlib import contextmanager, nullcontext
from pathlib import Path

from boomer.drama import media
from boomer.drama.project import file_lock, read, write

SCALE = 2
WEIGHTS = "RealESRGAN_x2plus.pth"
URL = "https://github.com/xinntao/Real-ESRGAN/releases/download/v0.2.1/" + WEIGHTS
SHA256 = "49fafd45f8fd7aa8d31ab2a22d14d91b536c34494a5cfe31eb5d89c2fa266abb"
CRF = 14                      # an intermediate (the final cut re-encodes it)
_MODEL = None
_MODEL_LOCK = threading.Lock()
_GPU_LOCK = threading.RLock()  # one segment on the GPU at a time in this process
_HELD = 0
GPU_WAIT = 6 * 3600            # seconds another export may keep the GPU


def _log(msg: str) -> None:
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def _sha(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _folder() -> Path:
    return Path(os.getenv("VIDEO_BOOMER_SR_DIR", Path.home() / ".cache" / "video-boomer" / "sr"))


def _backend() -> str:
    return os.getenv("VIDEO_BOOMER_UPSCALE", "esrgan")


def release() -> None:
    """Free the network's GPU memory (another export or the listening model may need it next)."""
    global _MODEL
    with _MODEL_LOCK:
        if _MODEL is not None:
            import torch
            _MODEL = None
            torch.cuda.empty_cache()


@contextmanager
def gpu():
    """Hold the GPU for a run of segments: one process at a time across exports (several projects' `final` run side
    by side, and two copies of the network do not fit an 8 GB card next to other work); the outermost holder frees
    the network when it is done."""
    global _HELD
    if _backend() != "esrgan":
        yield
        return
    with _GPU_LOCK:
        outer = _HELD == 0
        lock = _folder() / "gpu.lock"
        if outer:
            try:
                with file_lock(lock, timeout=0):
                    pass
            except TimeoutError:
                _log("x2: waiting for the GPU (another export is upscaling)")
        with file_lock(lock, timeout=GPU_WAIT) if outer else nullcontext():
            _HELD += 1
            try:
                yield
            finally:
                _HELD -= 1
                if outer:
                    release()


def weights() -> Path:
    folder = _folder()
    path = folder / WEIGHTS
    if not path.is_file():
        folder.mkdir(parents=True, exist_ok=True)
        _log(f"downloading {WEIGHTS} to {folder}")
        tmp = path.with_suffix(".download")
        with urllib.request.urlopen(URL, timeout=300) as response:
            tmp.write_bytes(response.read())
        tmp.replace(path)
    if _sha(path) != SHA256:
        raise ValueError(f"unexpected checksum for {path}; delete it to download again")
    return path


def _network():
    import torch
    from torch import nn
    from torch.nn import functional as F

    class DenseBlock(nn.Module):
        def __init__(self, feat=64, grow=32):
            super().__init__()
            self.conv1 = nn.Conv2d(feat, grow, 3, 1, 1)
            self.conv2 = nn.Conv2d(feat + grow, grow, 3, 1, 1)
            self.conv3 = nn.Conv2d(feat + 2 * grow, grow, 3, 1, 1)
            self.conv4 = nn.Conv2d(feat + 3 * grow, grow, 3, 1, 1)
            self.conv5 = nn.Conv2d(feat + 4 * grow, feat, 3, 1, 1)
            self.lrelu = nn.LeakyReLU(0.2, inplace=True)

        def forward(self, x):
            x1 = self.lrelu(self.conv1(x))
            x2 = self.lrelu(self.conv2(torch.cat((x, x1), 1)))
            x3 = self.lrelu(self.conv3(torch.cat((x, x1, x2), 1)))
            x4 = self.lrelu(self.conv4(torch.cat((x, x1, x2, x3), 1)))
            return self.conv5(torch.cat((x, x1, x2, x3, x4), 1)) * 0.2 + x

    class RRDB(nn.Module):
        def __init__(self, feat=64):
            super().__init__()
            self.rdb1, self.rdb2, self.rdb3 = DenseBlock(feat), DenseBlock(feat), DenseBlock(feat)

        def forward(self, x):
            return self.rdb3(self.rdb2(self.rdb1(x))) * 0.2 + x

    class RRDBNet(nn.Module):
        """Real-ESRGAN's RRDBNet at scale 2: the input is pixel-unshuffled to half size first."""
        def __init__(self, feat=64, blocks=23):
            super().__init__()
            self.conv_first = nn.Conv2d(3 * 4, feat, 3, 1, 1)
            self.body = nn.Sequential(*[RRDB(feat) for _ in range(blocks)])
            self.conv_body = nn.Conv2d(feat, feat, 3, 1, 1)
            self.conv_up1 = nn.Conv2d(feat, feat, 3, 1, 1)
            self.conv_up2 = nn.Conv2d(feat, feat, 3, 1, 1)
            self.conv_hr = nn.Conv2d(feat, feat, 3, 1, 1)
            self.conv_last = nn.Conv2d(feat, 3, 3, 1, 1)
            self.lrelu = nn.LeakyReLU(0.2, inplace=True)

        def forward(self, x):
            feat = self.conv_first(F.pixel_unshuffle(x, 2))
            feat = feat + self.conv_body(self.body(feat))
            feat = self.lrelu(self.conv_up1(F.interpolate(feat, scale_factor=2, mode="nearest")))
            feat = self.lrelu(self.conv_up2(F.interpolate(feat, scale_factor=2, mode="nearest")))
            return self.conv_last(self.lrelu(self.conv_hr(feat)))

    return RRDBNet()


def model():
    """The loaded network on the GPU (half precision), shared by every clip of the process."""
    global _MODEL
    with _MODEL_LOCK:
        if _MODEL is None:
            try:
                import torch
            except ImportError as error:
                raise RuntimeError("x2 super-resolution needs CUDA PyTorch: pip install torch --index-url "
                                   "https://download.pytorch.org/whl/cu128") from error
            if not torch.cuda.is_available():
                raise RuntimeError("x2 super-resolution needs an NVIDIA GPU with CUDA PyTorch")
            state = torch.load(weights(), map_location="cpu", weights_only=True)
            state = state.get("params_ema") or state.get("params") or state
            net = _network()
            net.load_state_dict(state, strict=True)
            torch.backends.cudnn.benchmark = True
            _MODEL = net.eval().requires_grad_(False).half().to("cuda", memory_format=torch.channels_last)
        return _MODEL


def _size(src: Path) -> tuple[int, int, str]:
    v = next(s for s in media.probe(src)["streams"] if s["codec_type"] == "video")
    return int(v["width"]), int(v["height"]), v["r_frame_rate"]


ENCODE = ["-c:v", "libx264", "-crf", str(CRF), "-preset", "veryfast", "-pix_fmt", "yuv420p", "-color_range", "tv",
          "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-an", "-fps_mode", "passthrough"]


def _trim(start: int, end: int) -> str:
    return f"trim=start_frame={start}:end_frame={end},setpts=PTS-STARTPTS"


def repeats(src: Path, start: int, end: int) -> set[int]:
    """Frames of [start, end) (counted from start) that FFmpeg's mpdecimate drops as copies of the frame before.
    Seedance pads its motion with near-copies (about every 4th frame), which the cut drops with mpdecimate before
    retiming; the network sharpens the little noise between such a pair into a real difference, so a copy is given
    the upscaled frame before it instead: the cut still recognises it, and the GPU skips it."""
    out = subprocess.run([media.FFMPEG, "-hide_banner", "-nostats", "-i", str(src), "-map", "0:v:0", "-vf",
                          f"{_trim(start, end)},mpdecimate=max=1,showinfo", "-f", "null", "-"],
                         capture_output=True, text=True, encoding="utf-8", errors="replace")
    if out.returncode:
        raise RuntimeError(f"could not scan {src} for repeated frames: {out.stderr[-500:]}")
    rate = media.fps(src)
    kept = {round(float(t) * rate) for t in re.findall(r"pts_time:\s*([0-9.]+)", out.stderr)}
    return {k for k in range(1, end - start) if k not in kept}


def _esrgan(src: Path, dst: Path, start: int, end: int) -> None:
    import torch
    net = model()
    copies = repeats(src, start, end)
    width, height, rate = _size(src)
    if width % 2 or height % 2:
        raise ValueError(f"{src}: {width}x{height} cannot be pixel-unshuffled for x2")
    frame_bytes = width * height * 3
    decode = subprocess.Popen([media.FFMPEG, "-v", "error", "-i", str(src), "-map", "0:v:0", "-vf",
                               f"{_trim(start, end)},scale=in_color_matrix=bt709:in_range=tv,format=rgb24",
                               "-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                              stdout=subprocess.PIPE)
    encode = subprocess.Popen([media.FFMPEG, "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s",
                               f"{width * SCALE}x{height * SCALE}", "-framerate", rate, "-i", "-",
                               "-vf", "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p", *ENCODE, str(dst)],
                              stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    frames: queue.Queue = queue.Queue(maxsize=8)
    done: queue.Queue = queue.Queue(maxsize=8)

    def reader():
        while chunk := decode.stdout.read(frame_bytes):
            if len(chunk) < frame_bytes:
                break
            frames.put(chunk)
        frames.put(None)

    def writer():
        try:
            while (out := done.get()) is not None:
                encode.stdin.write(out)
        except OSError:             # the encoder died: keep draining, or the GPU loop blocks on a full queue
            while done.get() is not None:
                pass
        finally:
            try:
                encode.stdin.close()
            except OSError:
                pass

    threads = [threading.Thread(target=reader, daemon=True), threading.Thread(target=writer, daemon=True)]
    for t in threads:
        t.start()
    count, last = 0, None
    try:
        with torch.inference_mode():
            while (chunk := frames.get()) is not None:
                if last is None or count not in copies:
                    x = torch.frombuffer(bytearray(chunk), dtype=torch.uint8).to("cuda", non_blocking=True)
                    x = x.view(height, width, 3).permute(2, 0, 1).unsqueeze(0).half().div_(255)
                    y = net(x.contiguous(memory_format=torch.channels_last))
                    y = y.clamp_(0, 1).mul_(255).round_().byte()[0].permute(1, 2, 0).contiguous()
                    last = y.cpu().numpy().tobytes()
                done.put(last)
                count += 1
    finally:
        done.put(None)
        threads[1].join()
        decode.stdout.close()
        decode.wait()
        err = encode.communicate()[1]
    if decode.returncode or encode.returncode:
        raise RuntimeError(f"x2 super-resolution of {src} failed (decode exit {decode.returncode}, encode exit "
                           f"{encode.returncode}): {(err or b'').decode(errors='replace')[-2000:]}")
    if count == 0:
        raise RuntimeError(f"x2 super-resolution of {src}: no frames decoded")


def _lanczos(src: Path, dst: Path, start: int, end: int) -> None:
    width, height, _ = _size(src)
    media.run([media.FFMPEG, "-v", "error", "-y", "-i", src, "-map", "0:v:0",
               "-vf", f"{_trim(start, end)},scale={width * SCALE}:{height * SCALE}:flags=lanczos", *ENCODE, dst])


def _key(src: Path) -> dict:
    backend = _backend()
    return {"source": _sha(src), "model": WEIGHTS if backend == "esrgan" else backend}


def cached(src: Path, dst: Path, start: int, end: int) -> int | None:
    """The source frame dst starts at if dst holds frames [start, end) of src's current content, else None."""
    note = Path(dst).with_suffix(".json")
    old = read(note, {}) if Path(dst).exists() else {}
    key = _key(src)
    if {k: old.get(k) for k in key} == key and old.get("start", 1 << 30) <= start and old.get("end", -1) >= end:
        return old["start"]
    return None


def _frame_count(src: Path) -> int:
    v = next(s for s in media.probe(src)["streams"] if s["codec_type"] == "video")
    if v.get("nb_frames"):
        return int(v["nb_frames"])
    num, den = (float(x) for x in v["r_frame_rate"].split("/"))
    return round(float(v.get("duration") or media.duration(src)) * num / den)


def _upscale(src: Path, dst: Path, start: int, end: int) -> None:
    backend = _backend()
    if backend == "lanczos":
        _lanczos(src, dst, start, end)
    elif backend == "esrgan":
        with gpu():
            _esrgan(src, dst, start, end)
    else:
        raise ValueError(f"VIDEO_BOOMER_UPSCALE={backend!r}: use esrgan (default) or lanczos (tests only)")


def off_copies(copies: set[int], start: int, end: int, count: int) -> tuple[int, int]:
    """[start, end) widened so that neither edge sits on a padding copy (`copies`: source frames, as repeats() finds
    them from frame 0): the range does not start on a copy, nor end right before one. A piece's first frame always
    goes through the network on its own, so a copy there would no longer match the frame before it at a join."""
    while start > 0 and start in copies:
        start -= 1
    while end < count and end in copies:
        end += 1
    return start, end


def segment(src: Path, dst: Path, start: int, end: int) -> tuple[Path, int]:
    """Frames [start, end) of src upscaled 2x into dst, widened off padding copies (off_copies); returns (dst, the
    source frame dst starts at). An existing dst from the same src content that covers the range is reused; one
    that overlaps it gets only the missing frames before and after it upscaled and joined on, unless the edge it
    would be joined at sits on a copy (a segment from before edges were kept off copies): then it is redone."""
    src, dst = Path(src), Path(dst)
    count = _frame_count(src)
    end = max(start + 1, min(end, count))       # a trim's handles may ask past the clip's last frame
    first = cached(src, dst, start, end)
    if first is not None:
        return dst, first
    key = _key(src)
    copies = repeats(src, 0, count)
    start, end = off_copies(copies, start, end, count)
    note = dst.with_suffix(".json")
    old = read(note, {}) if dst.exists() else {}
    dst.parent.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    joins = {k: old.get(k) for k in key} == key and old.get("start", 1 << 30) < end and old.get("end", -1) > start
    if joins and ((start < old["start"] and old["start"] in copies) or (end > old["end"] and old["end"] in copies)):
        joins = False                   # a join would land on a copy: upscale the range whole instead
    if joins:
        a, b = min(start, old["start"]), max(end, old["end"])
        pieces, new = [], []
        if a < old["start"]:
            pieces.append(dst.with_suffix(".head.mp4"))
            new.append((a, old["start"], pieces[-1]))
        keep = dst.with_suffix(".keep.mp4")
        dst.replace(keep)
        pieces.append(keep)
        if b > old["end"]:
            pieces.append(dst.with_suffix(".tail.mp4"))
            new.append((old["end"], b, pieces[-1]))
        try:
            for x, y, path in new:
                _upscale(src, path, x, y)
            listing = dst.with_suffix(".txt")
            listing.write_text("".join(f"file '{q.resolve().as_posix()}'\n" for q in pieces), encoding="utf-8")
            tmp = dst.with_suffix(".sr.mp4")
            media.run([media.FFMPEG, "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", listing, "-c", "copy",
                       tmp])
            tmp.replace(dst)
        except Exception:
            if keep.exists() and not dst.exists():
                keep.replace(dst)
            raise
        for q in [*pieces, dst.with_suffix(".txt")]:
            if q != dst:
                q.unlink(missing_ok=True)
        added = sum(y - x for x, y, _ in new)
    else:
        a, b = start, end
        tmp = dst.with_suffix(".sr.mp4")
        _upscale(src, tmp, a, b)
        tmp.replace(dst)
        added = b - a
    write(note, {**key, "start": a, "end": b})
    _log(f"x2 {src.name} frames {a}-{b} -> {dst.parent.name}/{dst.name} ({added} upscaled, "
         f"{time.monotonic() - started:.0f}s)")
    return dst, a
