"""Decoding of one live view JPEG, without `gphoto2`."""

from __future__ import annotations

import io
import zlib

from PIL import Image

from scanassistant.camera.backend import LiveViewFrame
from scanassistant.camera.errors import CameraFrameError
from scanassistant.journal.techlog import get_logger


def decode_preview_jpeg(jpeg_bytes: bytes) -> LiveViewFrame:
    """RGB frame of a live view JPEG. Raises `CameraFrameError` (carrying the
    payload size) when it is empty or cut short: the camera sometimes answers
    `capture_preview` with a few hundred bytes of headers and no image."""
    size = len(jpeg_bytes)
    try:
        image = Image.open(io.BytesIO(jpeg_bytes)).convert("RGB")
    except (OSError, ValueError) as exc:
        get_logger().debug("unreadable live view frame (%d bytes): %s", size, exc)
        raise CameraFrameError(
            f"empty or truncated live view frame ({size} bytes): {exc}", size=size
        ) from exc
    return LiveViewFrame(
        width=image.width,
        height=image.height,
        rgb_bytes=image.tobytes(),
        source_size=size,
        source_crc=zlib.crc32(jpeg_bytes),
    )
