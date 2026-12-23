import asyncio
from collections.abc import AsyncGenerator

from spectra_inspector_server._file_tree_handling import EDAXPathHandler
from spectra_inspector_server.model import (
    Spectrum1dDict,
    raveledImage,
    renderedImage,
)

OpsReturnType = raveledImage | Spectrum1dDict | renderedImage
OptionalOpsReturnType = OpsReturnType | None
LifespanGenerator = AsyncGenerator[dict[str, EDAXPathHandler | asyncio.Queue]]  # type:ignore[type-arg]
