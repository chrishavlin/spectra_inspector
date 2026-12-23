"""Reading a sample's images and shrinking them for a browser.

The source files are never modified. Sizes and renderings are of the image as
displayed, with a JPEG's EXIF orientation applied (Pillow does the same for a
TIFF by itself), which is how OpenCV, and so the mosaic registration, reads
them.
"""

import io
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

from spectra_inspector_server._logging import spectraLogger
from spectra_inspector_server.model import renderedImage

# whole-sample mosaics are legitimately bigger than Pillow's decompression bomb
# limit, and the files are the operator's own data
Image.MAX_IMAGE_PIXELS = None

_UNREADABLE = (OSError, ValueError, SyntaxError)
_EXIF_ORIENTATION = 0x0112
# the formats whose orientation is left for the reader to apply. A PNG's is
# ignored: finding it can mean decoding the whole image.
_ORIENTED_FORMATS = frozenset({"JPEG", "MPO"})
_CACHED_RENDERINGS = 32


def image_size(path: Path) -> tuple[int, int] | None:
    """The full (width, height) of an image, read from its header; None if it
    cannot be read."""
    try:
        with Image.open(path) as image:
            width, height = image.size
            # orientations from 5 up turn the image on its side
            if (
                image.format in _ORIENTED_FORMATS
                and image.getexif().get(_EXIF_ORIENTATION, 1) >= 5
            ):
                return height, width
            return width, height
    except _UNREADABLE:
        spectraLogger.warning("Could not read image %s", path, exc_info=True)
        return None


def _to_8bit(image: Image.Image) -> Image.Image:
    """Stretch a 16-bit or float image to its own range, which a plain mode
    conversion would clip."""
    values = np.asarray(image, dtype=np.float32)
    low, high = float(values.min()), float(values.max())
    scale = 255.0 / (high - low) if high > low else 0.0
    return Image.fromarray(((values - low) * scale).astype(np.uint8))


@lru_cache(maxsize=_CACHED_RENDERINGS)
def _render(
    path: Path,
    max_size: int,
    mtime_ns: int,  # noqa: ARG001  (part of the cache key)
    n_bytes: int,  # noqa: ARG001
) -> renderedImage:
    with Image.open(path) as source:
        image: Image.Image = source
        if source.format in _ORIENTED_FORMATS:
            # lets the JPEG decoder skip resolution that would be thrown away
            source.draft(None, (max_size, max_size))
            image = ImageOps.exif_transpose(source)
        if image.mode.startswith(("I", "F")):
            image = _to_8bit(image)
        has_alpha = "A" in image.getbands() or "transparency" in image.info
        if has_alpha:
            image = image.convert("RGBA")
        elif image.mode != "L":
            image = image.convert("RGB")
        image.thumbnail((max_size, max_size))
        buffer = io.BytesIO()
        if has_alpha:
            image.save(buffer, format="PNG")
        else:
            image.save(buffer, format="JPEG", quality=90)
    media_type = "image/png" if has_alpha else "image/jpeg"
    return renderedImage(content=buffer.getvalue(), media_type=media_type)


def render_image(path: Path, max_size: int) -> renderedImage | None:
    """The image as a JPEG (PNG when it has transparency) no longer than
    ``max_size`` pixels on either edge, None if it cannot be read. Cached in
    the calling process until the file changes."""
    try:
        stat = path.stat()
        return _render(path, max_size, stat.st_mtime_ns, stat.st_size)
    except _UNREADABLE:
        spectraLogger.warning("Could not render image %s", path, exc_info=True)
        return None
