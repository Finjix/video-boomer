"""Offline workflow regression tests."""
import os

# The cut upscales clips 2x on the GPU; the synthetic test clips (and the `final` subprocesses) use an FFmpeg resize.
os.environ.setdefault("VIDEO_BOOMER_UPSCALE", "lanczos")
