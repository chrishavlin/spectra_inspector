"""Finding a sample's images (slab photo, BSE and CL mosaics) on disk.

For each directory holding one of the sample's filesets, the images are those
of the first directory, from that one up to and including the data root, that
holds any: the walk ``scripts/match_bse_to_mosaic.py`` makes to find a
mosaic. Any ``IMAGE_SUFFIXES`` file counts, whatever its name, except that
script's own output and hidden files. A sample whose filesets lead to
different image directories gets the images of all of them, ordered by
directory and then by name.

``scan_exclude.yaml`` applies, and a file resolving to somewhere outside the
data root is passed over.
"""

import re
from pathlib import Path

from spectra_inspector_server._database.on_disk_db import OnDiskDatabase
from spectra_inspector_server._database.scan_exclude import ScanExclusions
from spectra_inspector_server._logging import spectraLogger

# .bmp is left out: it is the per-map BSE image of an EDAX fileset
IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".tif", ".tiff"})
_SCRIPT_OUTPUT_ENDINGS = ("_overlay.png", "_registration_check.png")


def _sample_directories(database: OnDiskDatabase, sample_id: str) -> list[Path] | None:
    """The directories holding the maps and spectra of ``sample_id``, or None
    when the database has no such sample."""
    directories: set[Path] = set()
    known = False
    for name, sample in database.available_samples.items():
        if sample != sample_id:
            continue
        known = True
        if (fileset := database.available_maps.get(name)) is not None:
            directories.add(fileset.spd.parent)
        if (spc := database.available_spectra.get(name)) is not None:
            directories.add(spc.parent)
    return sorted(directories) if known else None


def _sort_key(path: Path) -> tuple[str, list[tuple[int, int, str]]]:
    """By directory, then by name with digit runs in numeric order."""
    name = [
        (0, int(part), "") if part.isdecimal() else (1, 0, part.lower())
        for part in re.split(r"(\d+)", path.name)
        if part
    ]
    return path.parent.as_posix(), name


def _is_image(path: Path, root: Path, exclusions: ScanExclusions) -> bool:
    name = path.name.lower()
    if (
        name.startswith(".")
        or path.suffix.lower() not in IMAGE_SUFFIXES
        or name.endswith(_SCRIPT_OUTPUT_ENDINGS)
        or exclusions.excludes(path)
        or not path.is_file()
    ):
        return False
    return path.resolve().is_relative_to(root)


def _images_in(directory: Path, root: Path, exclusions: ScanExclusions) -> list[Path]:
    try:
        return [p for p in directory.iterdir() if _is_image(p, root, exclusions)]
    except OSError:
        spectraLogger.warning("Could not read directory %s, skipping", directory)
        return []


def _images_above(
    start: Path, data_root: Path, exclusions: ScanExclusions
) -> list[Path]:
    root = data_root.resolve()
    try:
        relative = start.relative_to(data_root)
    except ValueError:
        # a working directory arrives resolved, the data root as configured
        try:
            relative = start.resolve().relative_to(root)
        except ValueError:
            return []
    directory = data_root / relative
    while True:
        found = _images_in(directory, root, exclusions)
        if found or directory == data_root:
            return found
        directory = directory.parent


def find_sample_images(database: OnDiskDatabase, sample_id: str) -> list[Path] | None:
    """The image files of ``sample_id``, each below ``database.data_root`` as
    configured; None when the database has no such sample."""
    directories = _sample_directories(database, sample_id)
    if directories is None:
        return None
    found: set[Path] = set()
    for directory in directories:
        found.update(
            _images_above(directory, database.data_root, database.scan_exclusions)
        )
    return sorted(found, key=_sort_key)
