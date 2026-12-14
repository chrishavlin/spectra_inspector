from pathlib import Path

import numpy as np

from spectra_inspector_server.processor.file_loaders import load_spd_into_memmap


def test_spd_larger_than_uint32_max(tmp_path: Path) -> None:
    """A sparse file just over 4 GiB, with a header typed as rsciio returns it."""
    nx, ny, n_channels, offset = 2048, 1600, 1311, 1068
    payload_size = nx * ny * n_channels
    assert payload_size > np.iinfo(np.uint32).max

    spd = tmp_path / "big.spd"
    with spd.open("wb") as f:
        f.truncate(offset + payload_size)
        f.seek(offset)
        f.write(b"\x07")

    header = {
        "nPoints": np.int32(nx),
        "nLines": np.uint32(ny),
        "nChannels": np.uint32(n_channels),
        "countBytes": np.uint32(1),
        "dataOffset": np.uint32(offset),
    }
    data = load_spd_into_memmap(header, str(spd))

    assert data.shape == (ny, nx, n_channels)
    assert data[0, 0, 0] == 7
