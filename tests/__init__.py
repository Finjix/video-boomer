"""Offline workflow regression tests."""
import os

# The cut upscales clips 2x on the GPU; the synthetic test clips (and the `final` subprocesses) use an FFmpeg resize.
os.environ.setdefault("VIDEO_BOOMER_UPSCALE", "lanczos")
# The picture review's face and text detectors (downloaded models) run only in the test that asks for them.
os.environ.setdefault("VIDEO_BOOMER_VISION", "0")

# Tests patch sys.modules (a fake lumos_api); an extension module first imported inside such a patch is dropped when
# it ends and cannot be loaded a second time, so the ones the picture review needs are loaded here once.
import cv2  # noqa: E402,F401
import numpy  # noqa: E402,F401
