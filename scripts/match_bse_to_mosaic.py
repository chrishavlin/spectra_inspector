# /// script
# requires-python = ">=3.12"
# dependencies = [
#   "mosaic-inset-mapper",
#   "python-pptx>=1.0.2",
#   "spectra_inspector_server",
# ]
#
# [tool.uv.sources]
# mosaic-inset-mapper = { git = "https://github.com/chrishavlin/mosaic-inset-mapper" }
# spectra_inspector_server = { path = "../packages/spectra_inspector_server" }
# ///
"""Locate each EDAX map's BSE image on its sample's BSE mosaic.

Every EDAX fileset carries a ``.bmp`` BSE image of the mapped area, and sits
somewhere below a sample directory holding a ``C-* BSE Map.png`` mosaic of the
whole sample. For each fileset this script walks up from its directory, no
further than the data root, to the first directory holding such a mosaic, and
registers the ``.bmp`` on it with ``mosaic-inset-mapper``. Filesets are found
with the server's own scan, so scan exclusions and
``SPECTRA_INSPECTOR_DB_ALLOW_MIXED_BASENAMES`` apply as they do in the app.

``--find-bmps``, for a single sample only, skips the server's scan and
registers every ``.bmp`` below the sample directory instead, with or without
an EDAX map beside it: spectrum acquisitions exported without a ``.spc``, for
one, are not maps to the server. Any ``.bmp`` is taken for a BSE image, so a
stray one ends up ``not_found``.

``--exclude PATTERN``, repeatable, leaves out paths as a pattern of the data
root's ``scan_exclude.yaml`` does (same syntax, relative to the data root), on
top of that file's own patterns, without hiding anything from the app.

Outputs, written into the data tree, are named after the map's ``.spd``, or
with ``--find-bmps`` after the ``.bmp`` (the same name for an ordinary map):

- ``<basename>_registration.json`` beside it: the library's result
  (status ``matched``, ``review`` or ``not_found``, corners, scale, rotation,
  scores), the inputs relative to the data root and the configuration used.
- ``<basename>_registration_check.png`` beside it: the BSE image next
  to the mosaic patch it was matched to. Not written when there is no
  candidate location at all.
- ``<mosaic stem>_overlay.png`` beside the mosaic: every located map outlined
  on the mosaic and labelled with its basename.

A fileset with no ``.bmp``, with no mosaic above it, or with more than one
mosaic in the nearest directory that has any is logged and skipped, as is an
image that cannot be read. A mosaic is skipped when all of its maps already
have a registration and its overlay exists; otherwise all of its maps are
registered again, so that the overlay shows them all. ``--overwrite`` redoes
everything.

``--report PATH`` writes, after the run, a PowerPoint deck of the current
state of every mosaic in scope, whether registered now or skipped as already
done: a summary slide, then for each mosaic a slide of the mosaic beside its
overlay, followed by a slide per map: the mosaic around that map with only it
outlined (the whole mosaic, plain, if it was not located) beside its check
image, below which are its plain ``.bmp`` and the mosaic inside its outline,
sampled on the ``.bmp``'s pixels (only the check image's contrast is
stretched). It reads only the files
in the data tree, so a second run with ``--report`` and nothing left to do
just writes the report. A PATH ending in ``.pptx`` gets one deck; any other
PATH is a directory that gets ``<sample>_registration_report.pptx`` for a
sample, or with ``--all`` one ``<mosaic stem>_registration_report.pptx`` per
mosaic. Mosaics and overlays are shrunk to ``--report-max-px`` on their long
edge and every image is stored as JPEG, to keep the deck small.

``--workers N`` processes N mosaics at once, each in its own process holding
its mosaic in memory. A mosaic and all of its maps are one task, so this
speeds up ``--all`` but not a sample with a single mosaic.

Run it with uv from anywhere in the repository; uv builds an environment with
the mapper and this checkout's server package from the header above::

    uv run scripts/match_bse_to_mosaic.py C-36
    uv run scripts/match_bse_to_mosaic.py --all
    uv run scripts/match_bse_to_mosaic.py C-36 --dry-run
    uv run scripts/match_bse_to_mosaic.py C-2 --find-bmps
    uv run scripts/match_bse_to_mosaic.py C-36 --report ~/reports/
    uv run scripts/match_bse_to_mosaic.py --all \\
        --exclude "test of server data" --exclude "for chris student data"

``SAMPLE`` is a directory: an absolute path inside the data root, a path
relative to the data root, or the name of exactly one directory anywhere below
it. The data root is read from the server's settings unless ``--data-root`` is
given. Settings come from the server package's ``.env``, wherever the
script is run from.
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime
import io
import json
import logging
import os
import re
import sys
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
from mosaic_inset_mapper import (
    LocateConfig,
    Result,
    draw_check,
    draw_overlay,
    load_gray,
    locate_many,
)
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.presentation import Presentation as PresentationType
from pptx.slide import Slide
from pptx.util import Emu, Inches, Pt
from spectra_inspector_server._database.scan_exclude import (
    ScanExclusions,
    load_scan_exclusions,
)
from spectra_inspector_server._file_tree_handling import EDAXPathHandler
from spectra_inspector_server._logging import spectraLogger
from spectra_inspector_server.model import EDAX_file_set
from spectra_inspector_server.settings import ENV_FILE, ENV_PREFIX, Settings

MOSAIC_GLOB = "C-* BSE Map.png"
# outcome -> heading of its list in the final summary; outcomes not here
# (matched, already done) are counted but not listed
LISTED_OUTCOMES = {
    "no mosaic": "Missing mosaics",
    "not_found": "Could not match",
    "review": "Needs review",
    "no bmp": "No .bmp",
    "unreadable mosaic": "Unreadable mosaic",
    "unreadable bmp": "Unreadable .bmp",
    "write failed": "Could not write registration",
    "worker failed": "Worker failed",
}

Outcomes = defaultdict[str, list[str]]
"""Outcome -> the maps that had it, by the path of their .spd (their .bmp
with ``--find-bmps``) relative to the data root."""
SERVER_ENV_FILE = (
    Path(__file__).resolve().parent.parent
    / "packages"
    / "spectra_inspector_server"
    / ENV_FILE
)


@dataclass(frozen=True)
class MapEntry:
    """One BSE image to register. ``anchor`` is the file its outputs sit
    beside and are named after: the map's ``.spd``, or the ``.bmp`` itself
    when there is no map."""

    name: str
    bmp: Path
    anchor: Path
    spd: Path | None = None

    @property
    def json_path(self) -> Path:
        return self.anchor.parent / f"{self.anchor.stem}_registration.json"

    @property
    def check_path(self) -> Path:
        return self.anchor.parent / f"{self.anchor.stem}_registration_check.png"


def overlay_path(mosaic: Path) -> Path:
    return mosaic.with_name(f"{mosaic.stem}_overlay.png")


def find_mosaic(start: Path, data_root: Path) -> Path | None:
    """The mosaic in the nearest directory, from ``start`` up to
    ``data_root``, that holds any; ``None`` if there is none or that
    directory holds several, either logged."""
    root = data_root.resolve()
    directory = start.resolve()
    while True:
        found = sorted(directory.glob(MOSAIC_GLOB))
        if len(found) == 1:
            return found[0]
        if len(found) > 1:
            spectraLogger.warning(
                "%s: more than one mosaic in %s: %s",
                start,
                directory,
                [p.name for p in found],
            )
            return None
        if directory == root or directory.parent == directory:
            spectraLogger.warning(
                "%s: no %r between it and the data root", start, MOSAIC_GLOB
            )
            return None
        directory = directory.parent


def resolve_sample_dir(sample: str, data_root: Path) -> Path:
    """The directory ``sample`` names; raises ``ValueError`` if it is not
    exactly one directory inside the data root."""
    root = data_root.resolve()
    candidate = Path(sample)
    if not candidate.is_absolute():
        candidate = root / candidate
    if candidate.is_dir():
        resolved = candidate.resolve()
        if not resolved.is_relative_to(root):
            msg = f"{sample} is not inside the data root {root}"
            raise ValueError(msg)
        return resolved
    if Path(sample).name != sample:
        msg = f"no directory {sample} under {root}"
        raise ValueError(msg)
    matches = sorted(p for p in root.rglob(sample) if p.is_dir())
    if not matches:
        msg = f"no directory named {sample} under {root}"
        raise ValueError(msg)
    if len(matches) > 1:
        listing = "\n  ".join(str(p) for p in matches)
        msg = f"{len(matches)} directories named {sample}, give a path:\n  {listing}"
        raise ValueError(msg)
    return matches[0]


def scan_filesets(
    data_root: Path, sample_dir: Path | None, allow_mixed_basenames: bool
) -> dict[str, EDAX_file_set]:
    ph = EDAXPathHandler(
        data_root, init_db=False, allow_mixed_basenames=allow_mixed_basenames
    )
    if sample_dir is None:
        ph.database.inspect(ph)
    else:
        ph.database.set_working_directory(ph, sample_dir)
    return dict(ph.database.available_maps)


def build_exclusions(data_root: Path, extra: list[str]) -> ScanExclusions:
    """The data root's ``scan_exclude.yaml`` patterns plus ``extra``."""
    from_file = load_scan_exclusions(data_root)
    return ScanExclusions(data_root, [*from_file.patterns, *extra])


def entries_from_filesets(
    filesets: dict[str, EDAX_file_set],
    exclusions: ScanExclusions,
    data_root: Path,
    outcomes: Outcomes,
) -> list[MapEntry]:
    entries = []
    for name in sorted(filesets):
        fileset = filesets[name]
        if exclusions.excludes(fileset.spd):
            continue
        if fileset.bmp is None or not fileset.bmp.is_file():
            spectraLogger.warning("%s: no .bmp in %s", name, fileset.spd.parent)
            outcomes["no bmp"].append(_relative(fileset.spd, data_root))
            continue
        entries.append(MapEntry(name, fileset.bmp, fileset.spd, fileset.spd))
    return entries


def find_bmps(
    sample_dir: Path, exclusions: ScanExclusions, data_root: Path
) -> list[MapEntry]:
    """Every ``.bmp`` below ``sample_dir`` that ``exclusions`` lets through,
    excluded directories not entered."""
    entries = []
    for dirpath, dirnames, filenames in os.walk(sample_dir):
        directory = Path(dirpath)
        dirnames[:] = sorted(
            d for d in dirnames if not exclusions.excludes(directory / d)
        )
        for filename in sorted(filenames):
            path = directory / filename
            if path.suffix.lower() == ".bmp" and not exclusions.excludes(path):
                spd = path.with_suffix(".spd")
                entries.append(
                    MapEntry(path.stem, path, path, spd if spd.is_file() else None)
                )
    return entries


def group_by_mosaic(
    entries: list[MapEntry], data_root: Path, outcomes: Outcomes
) -> dict[Path, list[MapEntry]]:
    groups: dict[Path, list[MapEntry]] = defaultdict(list)
    for entry in entries:
        mosaic = find_mosaic(entry.anchor.parent, data_root)
        if mosaic is None:
            outcomes["no mosaic"].append(_relative(entry.anchor, data_root))
            continue
        groups[mosaic].append(entry)
    return dict(groups)


def natural_key(text: str | Path) -> list[str | int]:
    """Sort key putting digit runs in numeric order: C-8 before C-43, Map 2
    before Map 10."""
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", str(text))]


def _relative(path: Path, data_root: Path) -> str:
    try:
        return str(path.resolve().relative_to(data_root.resolve()))
    except ValueError:
        return str(path)


def _write_png(path: Path, image: np.ndarray) -> None:
    ok, encoded = cv2.imencode(".png", image)
    if not ok:
        msg = f"could not encode {path}"
        raise OSError(msg)
    encoded.tofile(path)


def write_registration(
    entry: MapEntry,
    subset: np.ndarray,
    mosaic_image: np.ndarray,
    mosaic: Path,
    result: Result,
    config: LocateConfig,
    data_root: Path,
) -> None:
    report = {
        **result.to_dict(),
        "inputs": {
            "map": entry.name,
            "subset": _relative(entry.bmp, data_root),
            "mosaic": _relative(mosaic, data_root),
            "spd": _relative(entry.spd, data_root) if entry.spd else None,
        },
        "config": config.to_dict(),
    }
    entry.json_path.write_text(json.dumps(report, indent=2) + "\n")
    if result.status != "not_found" or result.other_candidates:
        _write_png(entry.check_path, draw_check(subset, mosaic_image, result, config))
    else:
        entry.check_path.unlink(missing_ok=True)


def is_done(mosaic: Path, entries: list[MapEntry]) -> bool:
    return (
        all(e.json_path.is_file() for e in entries) and overlay_path(mosaic).is_file()
    )


def process_mosaic(
    mosaic: Path,
    entries: list[MapEntry],
    config: LocateConfig,
    data_root: Path,
) -> Outcomes:
    """Register every map of one mosaic and draw its overlay; failures are
    logged and recorded, never raised."""
    outcomes: Outcomes = defaultdict(list)
    try:
        mosaic_image = load_gray(mosaic, config)
    except (OSError, ValueError):
        spectraLogger.warning("could not read mosaic %s", mosaic, exc_info=True)
        outcomes["unreadable mosaic"].extend(
            _relative(e.anchor, data_root) for e in entries
        )
        return outcomes

    readable: list[tuple[MapEntry, np.ndarray]] = []
    for entry in entries:
        try:
            readable.append((entry, load_gray(entry.bmp, config)))
        except (OSError, ValueError):
            spectraLogger.warning("could not read %s", entry.bmp, exc_info=True)
            outcomes["unreadable bmp"].append(_relative(entry.anchor, data_root))

    spectraLogger.info("%s: registering %d maps", mosaic, len(readable))
    results: list[Result] = []
    labels: list[str] = []
    subsets = (subset for _entry, subset in readable)
    for (entry, subset), result in zip(
        readable, locate_many(subsets, mosaic_image, config=config), strict=True
    ):
        spectraLogger.info(
            "%s: %s (scale %s, rotation %s deg)",
            entry.name,
            result.status,
            result.scale,
            result.rotation_deg,
        )
        anchor = _relative(entry.anchor, data_root)
        outcomes[result.status].append(anchor)
        try:
            write_registration(
                entry, subset, mosaic_image, mosaic, result, config, data_root
            )
        except (OSError, ValueError):
            spectraLogger.warning(
                "%s: could not write its registration", entry.name, exc_info=True
            )
            outcomes["write failed"].append(anchor)
        results.append(result)
        labels.append(entry.anchor.stem)

    if results:
        try:
            _write_png(
                overlay_path(mosaic), draw_overlay(mosaic_image, results, labels)
            )
        except (OSError, ValueError):
            spectraLogger.warning(
                "could not write the overlay of %s", mosaic, exc_info=True
            )
    return outcomes


def _init_worker(log_level: int, cv2_threads: int) -> None:
    spectraLogger.setLevel(log_level)
    logging.getLogger().setLevel(log_level)
    cv2.setNumThreads(cv2_threads)


def _process_in_worker(
    task: tuple[Path, list[MapEntry], LocateConfig, Path],
) -> Outcomes:
    return process_mosaic(*task)


def run(
    groups: dict[Path, list[MapEntry]],
    config: LocateConfig,
    data_root: Path,
    overwrite: bool,
    workers: int,
) -> Outcomes:
    """Process each mosaic in ``groups``, over ``workers`` processes when more
    than one. A mosaic is one task, so a sample with one mosaic gains nothing
    from more workers. Each worker gets an even share of OpenCV's threads."""
    outcomes: Outcomes = defaultdict(list)
    tasks = []
    for mosaic in sorted(groups):
        entries = groups[mosaic]
        if is_done(mosaic, entries) and not overwrite:
            spectraLogger.info(
                "%s: all %d maps already registered", mosaic, len(entries)
            )
            outcomes["already done"].extend(
                _relative(e.anchor, data_root) for e in entries
            )
        else:
            tasks.append((mosaic, entries, config, data_root))
    if not tasks:
        return outcomes

    if workers == 1:
        for task in tasks:
            _merge(outcomes, process_mosaic(*task))
        return outcomes

    # largest first, so a big mosaic does not start last and hold up the end
    tasks.sort(key=lambda task: len(task[1]), reverse=True)
    n_workers = min(workers, len(tasks))
    cv2_threads = max(1, (os.cpu_count() or 1) // n_workers)
    with ProcessPoolExecutor(
        max_workers=n_workers,
        initializer=_init_worker,
        initargs=(spectraLogger.getEffectiveLevel(), cv2_threads),
    ) as pool:
        futures = {pool.submit(_process_in_worker, task): task for task in tasks}
        for future in as_completed(futures):
            mosaic, entries = futures[future][:2]
            try:
                _merge(outcomes, future.result())
            except Exception:  # noqa: BLE001
                spectraLogger.warning("%s: worker failed", mosaic, exc_info=True)
                outcomes["worker failed"].extend(
                    _relative(e.anchor, data_root) for e in entries
                )
    return outcomes


def _merge(into: Outcomes, other: Outcomes) -> None:
    for outcome, maps in other.items():
        into[outcome].extend(maps)


def print_misses(outcomes: Outcomes) -> None:
    """Print, by outcome, every map that did not match cleanly."""
    for outcome, heading in LISTED_OUTCOMES.items():
        maps = outcomes.get(outcome)
        if not maps:
            continue
        print(f"\n{heading} ({len(maps)}):")
        for path in sorted(maps):
            print(f"  {path}")


REPORT_SUFFIX = "_registration_report.pptx"
# outcomes of maps that never reach a mosaic, so have no slide of their own
OFF_DECK_OUTCOMES = ("no mosaic", "no bmp")
SLIDE_W, SLIDE_H = Inches(13.333), Inches(7.5)
MARGIN = Inches(0.3)
TITLE_H = Inches(1.0)
CAPTION_H = Inches(0.35)
GAP = Inches(0.2)
# map slides: overlay at left, check above .bmp at right, captions rotated
MAP_TOP = Inches(0.65)
MAP_EDGE = Inches(0.15)
OVERLAY_MAX_W = Inches(4.0)
# a map's overlay: margin around its outline, as a multiple of the outline's
# longer side, and the long edge of the crop in pixels
CROP_MARGIN = 1.0
CROP_PX = 1200
ROW_GAP = Inches(0.08)
CHECK_HEADER_PX = 110
DEFAULT_BMP_PX = (1024, 800)
JPEG_QUALITY = 88
STATUS_RGB = {
    "matched": RGBColor(0x1A, 0x7F, 0x37),
    "review": RGBColor(0xC2, 0x6A, 0x00),
    "not_found": RGBColor(0xC0, 0x1C, 0x28),
}
NEUTRAL_RGB = RGBColor(0x55, 0x55, 0x55)


@dataclass(frozen=True)
class Deck:
    path: Path
    scope: str
    groups: dict[Path, list[MapEntry]]
    off_deck: bool
    """Whether the summary lists the run's maps with no mosaic or no .bmp,
    which belong to no mosaic and so to no particular deck."""


@dataclass(frozen=True)
class Loaded:
    """An image ready to place: JPEG ``data``, or ``None`` for a box saying
    ``missing``; ``size`` is the source's (width, height) in pixels, or a
    stand-in for a missing one."""

    data: bytes | None
    size: tuple[int, int]
    missing: str = "missing"


def _load(
    path: Path | None,
    max_px: int | None = None,
    missing: str = "missing",
    size: tuple[int, int] = (1, 1),
) -> Loaded:
    if path is None:
        return Loaded(None, size, missing)
    try:
        image = _read_image(path)
    except (OSError, ValueError):
        spectraLogger.warning("report: could not read %s", path, exc_info=True)
        return Loaded(None, size, "could not read")
    return Loaded(_jpeg(image, max_px), (image.shape[1], image.shape[0]))


def _read_mosaic(mosaic: Path) -> np.ndarray | None:
    """The mosaic as 8-bit grayscale, or ``None`` if it cannot be read."""
    try:
        return load_gray(mosaic)
    except (OSError, ValueError):
        spectraLogger.warning("report: could not read %s", mosaic, exc_info=True)
        return None


def _resized(image: np.ndarray, long_edge: int) -> tuple[np.ndarray, float]:
    """``image`` with its long edge at ``long_edge`` pixels, and the factor.
    Enlarging keeps nearest pixels, so the mosaic's own resolution shows."""
    height, width = image.shape[:2]
    factor = long_edge / max(height, width)
    if factor == 1:
        return image, factor
    size = (max(1, round(width * factor)), max(1, round(height * factor)))
    interpolation = cv2.INTER_AREA if factor < 1 else cv2.INTER_NEAREST
    return cv2.resize(image, size, interpolation=interpolation), factor


def _map_overlay(
    mosaic: np.ndarray, registration: dict | None, label: str, max_px: int
) -> Loaded:
    """The mosaic around this one map, cropped to its outline with a margin of
    ``CROP_MARGIN`` times the outline's longer side all round, and the map
    outlined; the whole mosaic, plain, if the map has no accepted location."""
    corners = (registration or {}).get("corners")
    if corners is None:
        image, _factor = _resized(mosaic, min(max_px, max(mosaic.shape)))
        canvas = cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
        return Loaded(_jpeg(canvas, None), (image.shape[1], image.shape[0]))
    points = np.asarray(corners, np.float64)
    low, high = points.min(axis=0), points.max(axis=0)
    margin = CROP_MARGIN * max(high - low)
    height, width = mosaic.shape[:2]
    x0, y0 = (max(0, int(v)) for v in np.floor(low - margin))
    x1 = min(width, int(np.ceil(high[0] + margin)) + 1)
    y1 = min(height, int(np.ceil(high[1] + margin)) + 1)
    image, factor = _resized(mosaic[y0:y1, x0:x1], min(max_px, CROP_PX))
    # pixel centres sit at integers, so scale about the outer corner
    scaled = (points - (x0, y0) + 0.5) * factor - 0.5
    result = Result(
        status=registration["status"],
        transform=None,
        corners=scaled,
        scale=None,
        rotation_deg=None,
        scores=None,
        tile_shifts=None,
        other_candidates=(),
    )
    canvas = draw_overlay(image, result, [label])
    return Loaded(_jpeg(canvas, None), (image.shape[1], image.shape[0]))


def _mosaic_patch(
    mosaic: np.ndarray, registration: dict | None, size: tuple[int, int]
) -> Loaded:
    """The mosaic inside the map's outline, sampled on the ``.bmp``'s pixel
    grid of ``size`` (width, height) as the check image's mosaic panel is,
    but with its contrast as it is."""
    transform = (registration or {}).get("transform")
    if transform is None:
        return Loaded(None, size, "not located")
    patch = cv2.warpAffine(
        mosaic,
        np.asarray(transform, np.float64),
        size,
        flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP,
    )
    return Loaded(_jpeg(cv2.cvtColor(patch, cv2.COLOR_GRAY2BGR), None), size)


def _place(slide: Slide, image: Loaded, box: tuple[float, float, float, float]) -> None:
    emu = [Emu(round(v)) for v in box]
    if image.data is not None:
        slide.shapes.add_picture(io.BytesIO(image.data), *emu)
        return
    shape = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, *emu)
    shape.fill.background()
    shape.line.color.rgb = NEUTRAL_RGB
    frame = shape.text_frame
    frame.text = image.missing
    frame.vertical_anchor = MSO_ANCHOR.MIDDLE
    frame.paragraphs[0].alignment = PP_ALIGN.CENTER
    frame.paragraphs[0].font.color.rgb = NEUTRAL_RGB


def _side_caption(
    slide: Slide,
    text: str,
    box: tuple[float, float, float, float],
    right: bool = False,
) -> None:
    """``text`` centred along the left edge of the image at ``box``, reading
    bottom to top, or with ``right`` along its right edge, reading top to
    bottom. A shape rotates about its centre, so the unrotated box is laid
    out around the centre the rotated one should have."""
    left, top, width, height = box
    offset = CAPTION_H / 2 + Inches(0.03)
    centre_x = left + width + offset if right else left - offset
    centre_y = top + height / 2
    unrotated = (centre_x - height / 2, centre_y - CAPTION_H / 2, height, CAPTION_H)
    _add_text(slide, tuple(round(v) for v in unrotated), [text], 12, center=True)
    slide.shapes[-1].rotation = 90 if right else 270


def plan_reports(
    dest: Path, groups: dict[Path, list[MapEntry]], sample_dir: Path | None
) -> list[Deck]:
    """The decks to write for ``dest``: one if it names a ``.pptx`` or a
    sample was given, else one per mosaic, named after it."""
    scope = sample_dir.name if sample_dir else "all samples"
    if dest.suffix.lower() == ".pptx":
        return [Deck(dest, scope, groups, off_deck=True)]
    if sample_dir is not None:
        return [Deck(dest / f"{sample_dir.name}{REPORT_SUFFIX}", scope, groups, True)]
    stems = Counter(m.stem for m in groups)
    decks = []
    for mosaic in sorted(groups, key=natural_key):
        name = mosaic.stem
        if stems[name] > 1:
            name = f"{mosaic.parent.name} {name}"
        decks.append(
            Deck(
                dest / f"{name}{REPORT_SUFFIX}",
                mosaic.stem,
                {mosaic: groups[mosaic]},
                False,
            )
        )
    return decks


def _read_image(path: Path) -> np.ndarray:
    image = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        msg = f"could not decode {path}"
        raise ValueError(msg)
    return image


def _jpeg(image: np.ndarray, max_px: int | None) -> bytes:
    height, width = image.shape[:2]
    if max_px and max(height, width) > max_px:
        factor = max_px / max(height, width)
        size = (max(1, round(width * factor)), max(1, round(height * factor)))
        image = cv2.resize(image, size, interpolation=cv2.INTER_AREA)
    ok, encoded = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, JPEG_QUALITY])
    if not ok:
        msg = "could not encode a JPEG"
        raise ValueError(msg)
    return encoded.tobytes()


def _add_text(
    slide: Slide,
    box: tuple[int, int, int, int],
    lines: list[str],
    size: int,
    color: RGBColor = NEUTRAL_RGB,
    bold: bool = False,
    center: bool = False,
) -> None:
    frame = slide.shapes.add_textbox(*(Emu(v) for v in box)).text_frame
    frame.word_wrap = True
    for i, line in enumerate(lines):
        paragraph = frame.paragraphs[0] if i == 0 else frame.add_paragraph()
        paragraph.text = line
        if center:
            paragraph.alignment = PP_ALIGN.CENTER
        font = paragraph.font
        font.size, font.bold, font.color.rgb = Pt(size), bold, color


def _new_slide(
    deck: PresentationType,
    title: str,
    subtitle: str,
    color: RGBColor = NEUTRAL_RGB,
    notes: list[str] | None = None,
    one_line: bool = False,
) -> Slide:
    """A blank slide with ``title`` above ``subtitle``, or with ``one_line``
    both on the title's line, the subtitle in smaller type after it."""
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    width = SLIDE_W - 2 * MARGIN
    if one_line:
        box = slide.shapes.add_textbox(MARGIN, MARGIN // 2, width, Inches(0.5))
        box.text_frame.word_wrap = True
        paragraph = box.text_frame.paragraphs[0]
        for text, size, bold, rgb in (
            (title, 24, True, color),
            (f"     {subtitle}", 13, False, NEUTRAL_RGB),
        ):
            run = paragraph.add_run()
            run.text = text
            run.font.size, run.font.bold, run.font.color.rgb = Pt(size), bold, rgb
    else:
        _add_text(
            slide, (MARGIN, MARGIN // 2, width, Inches(0.5)), [title], 24, color, True
        )
        _add_text(
            slide,
            (MARGIN, MARGIN // 2 + Inches(0.5), width, Inches(0.4)),
            [subtitle],
            13,
        )
    if notes:
        slide.notes_slide.notes_text_frame.text = "\n".join(notes)
    return slide


def _add_row(slide: Slide, panels: list[tuple[str, Loaded]]) -> None:
    """Lay ``panels`` out side by side at one height, as large as the slide
    allows, centred, each captioned below."""
    aspects = [image.size[0] / image.size[1] for _caption, image in panels]
    top = MARGIN + TITLE_H
    room_h = SLIDE_H - top - MARGIN - CAPTION_H
    room_w = SLIDE_W - 2 * MARGIN - GAP * (len(panels) - 1)
    height = min(room_h, room_w / sum(aspects))
    left = (SLIDE_W - height * sum(aspects) - GAP * (len(panels) - 1)) / 2
    top += (room_h - height) / 2
    for (caption, image), aspect in zip(panels, aspects, strict=True):
        width = height * aspect
        _place(slide, image, (left, top, width, height))
        caption_box = (round(left), round(top + height), round(width), CAPTION_H)
        _add_text(slide, caption_box, [caption], 12, center=True)
        left += width + GAP


def _add_map_panels(
    slide: Slide,
    overlay: Loaded,
    check: Loaded,
    bmp: Loaded,
    patch: Loaded,
    overlay_caption: str,
) -> None:
    """The map's overlay at left, captioned below; at right the check image
    above the ``.bmp`` and the mosaic ``patch``, at one scale so that the
    ``.bmp`` lines up below the check's subset panel and the patch below its
    mosaic panel. The check and ``.bmp`` are captioned at their left, the
    patch at its right."""
    room_h = SLIDE_H - MAP_TOP - MAP_EDGE
    aspect = overlay.size[0] / overlay.size[1]
    overlay_h = min(room_h - CAPTION_H, OVERLAY_MAX_W / aspect)
    overlay_w = overlay_h * aspect
    overlay_top = MAP_TOP + (room_h - CAPTION_H - overlay_h) / 2
    _place(slide, overlay, (MAP_EDGE, overlay_top, overlay_w, overlay_h))
    caption_box = (
        MAP_EDGE,
        round(overlay_top + overlay_h),
        round(overlay_w),
        CAPTION_H,
    )
    _add_text(slide, caption_box, [overlay_caption], 12, center=True)

    (check_w, check_h), (bmp_w, bmp_h) = check.size, bmp.size
    patch_w, patch_h = patch.size
    # the check is the subset panel and the mosaic panel, 10 pixels apart
    row_w = max(check_w, bmp_w + 10 + patch_w)
    row_h = max(bmp_h, patch_h)
    right = SLIDE_W - MAP_EDGE - CAPTION_H
    room_w = right - (MAP_EDGE + overlay_w + GAP + CAPTION_H)
    scale = min(room_w / row_w, (room_h - ROW_GAP) / (check_h + row_h))
    left = right - scale * row_w
    top = MAP_TOP + (room_h - ROW_GAP - scale * (check_h + row_h)) / 2
    bottom = top + scale * check_h + ROW_GAP
    check_box = (left, top, scale * check_w, scale * check_h)
    bmp_box = (left, bottom, scale * bmp_w, scale * bmp_h)
    patch_box = (right - scale * patch_w, bottom, scale * patch_w, scale * patch_h)
    for caption, image, box, at_right in (
        ("registration check (contrast stretched)", check, check_box, False),
        ("raw input image", bmp, bmp_box, False),
        ("raw mosaic, matched area", patch, patch_box, True),
    ):
        _place(slide, image, box)
        _side_caption(slide, caption, box, at_right)


def _load_registration(entry: MapEntry) -> dict | None:
    try:
        return json.loads(entry.json_path.read_text())
    except (OSError, ValueError):
        return None


def _describe(registration: dict | None) -> tuple[str, str]:
    """The status and a line of its scale, rotation and scores."""
    if registration is None:
        return "no registration", "no registration JSON was written"
    status = registration.get("status", "unknown")
    if registration.get("scale") is None:
        return status, "no accepted location"
    parts = [
        f"scale {registration['scale']:.4g}",
        f"rotation {registration['rotation_deg']:.2f}°",
        *(f"{k} {v:.3g}" for k, v in (registration.get("scores") or {}).items()),
    ]
    return status, "   ".join(parts)


def write_report(
    deck_plan: Deck, outcomes: Outcomes, data_root: Path, max_px: int
) -> None:
    """Write one deck: a summary, then per mosaic its slide and its maps'."""
    spectraLogger.info(
        "report: writing %s (%d maps)...",
        deck_plan.path,
        sum(len(e) for e in deck_plan.groups.values()),
    )
    deck = Presentation()
    deck.slide_width, deck.slide_height = SLIDE_W, SLIDE_H
    registrations = {
        entry: _load_registration(entry)
        for entries in deck_plan.groups.values()
        for entry in entries
    }

    summary_lines, notes = [], []
    totals: Counter[str] = Counter()
    for mosaic in sorted(deck_plan.groups, key=natural_key):
        entries = deck_plan.groups[mosaic]
        counts = Counter(_describe(registrations[e])[0] for e in entries)
        totals.update(counts)
        tally = ", ".join(f"{n} {s}" for s, n in sorted(counts.items()))
        summary_lines.append(
            f"{_relative(mosaic, data_root)}: {len(entries)} maps ({tally})"
        )
        for entry in entries:
            status = _describe(registrations[entry])[0]
            if status != "matched":
                notes.append(f"{status}: {_relative(entry.anchor, data_root)}")
    if deck_plan.off_deck:
        for outcome in OFF_DECK_OUTCOMES:
            maps = sorted(outcomes.get(outcome, []), key=natural_key)
            if maps:
                summary_lines.append(
                    f"{LISTED_OUTCOMES[outcome]}, not in this report: {len(maps)}"
                )
                notes.extend(f"{outcome}: {m}" for m in maps)
    total = ", ".join(f"{n} {s}" for s, n in sorted(totals.items())) or "no maps"
    slide = _new_slide(
        deck,
        f"BSE registration report: {deck_plan.scope}",
        f"{data_root}   ·   {datetime.date.today().isoformat()}   ·   {total}",
        notes=notes,
    )
    body = (
        MARGIN,
        MARGIN + TITLE_H,
        SLIDE_W - 2 * MARGIN,
        SLIDE_H - TITLE_H - 2 * MARGIN,
    )
    _add_text(slide, body, summary_lines, 14)

    for mosaic in sorted(deck_plan.groups, key=natural_key):
        entries = sorted(
            deck_plan.groups[mosaic], key=lambda e: natural_key(e.anchor.stem)
        )
        counts = Counter(_describe(registrations[e])[0] for e in entries)
        tally = ", ".join(f"{n} {s}" for s, n in sorted(counts.items()))
        slide = _new_slide(
            deck,
            mosaic.stem,
            f"{_relative(mosaic, data_root)}   ·   {len(entries)} maps: {tally}",
            notes=[
                _relative(mosaic, data_root),
                _relative(overlay_path(mosaic), data_root),
            ],
        )
        overlay = overlay_path(mosaic)
        mosaic_image = _load(mosaic, max_px)
        overlay_image = _load(
            overlay if overlay.is_file() else None,
            max_px,
            "no overlay",
            mosaic_image.size,
        )
        _add_row(slide, [("mosaic", mosaic_image), ("overlay", overlay_image)])
        gray = _read_mosaic(mosaic)
        for entry in entries:
            status, details = _describe(registrations[entry])
            check = entry.check_path if entry.check_path.is_file() else None
            slide = _new_slide(
                deck,
                f"{entry.anchor.stem}  [{status}]",
                details,
                STATUS_RGB.get(status, NEUTRAL_RGB),
                one_line=True,
                notes=[
                    _relative(entry.bmp, data_root),
                    _relative(entry.json_path, data_root),
                    _relative(entry.check_path, data_root),
                ],
            )
            bmp = _load(entry.bmp, size=DEFAULT_BMP_PX)
            bmp_w, bmp_h = bmp.size
            check_image = _load(
                check,
                missing="no candidate location"
                if registrations[entry]
                else "no check image",
                size=(2 * bmp_w + 10, bmp_h + CHECK_HEADER_PX),
            )
            registration = registrations[entry]
            if gray is None:
                map_overlay = Loaded(None, mosaic_image.size, "could not read mosaic")
                patch = Loaded(None, bmp.size, "could not read mosaic")
            else:
                map_overlay = _map_overlay(
                    gray, registration, entry.anchor.stem, max_px
                )
                patch = (
                    _mosaic_patch(gray, registration, bmp.size)
                    if bmp.data is not None
                    else Loaded(None, bmp.size, "could not read .bmp")
                )
            located = (registration or {}).get("corners") is not None
            _add_map_panels(
                slide,
                map_overlay,
                check_image,
                bmp,
                patch,
                "overlay" if located else "mosaic (not located)",
            )

    deck_plan.path.parent.mkdir(parents=True, exist_ok=True)
    deck.save(deck_plan.path)
    spectraLogger.info("report: wrote %s", deck_plan.path)


def write_reports(
    dest: Path,
    groups: dict[Path, list[MapEntry]],
    sample_dir: Path | None,
    outcomes: Outcomes,
    data_root: Path,
    max_px: int,
) -> bool:
    """Write every deck for ``dest``; ``False`` if any could not be written."""
    ok = True
    for deck_plan in plan_reports(dest, groups, sample_dir):
        try:
            write_report(deck_plan, outcomes, data_root, max_px)
        except (OSError, ValueError):
            spectraLogger.warning(
                "report: could not write %s", deck_plan.path, exc_info=True
            )
            ok = False
    return ok


def build_config(
    config_file: Path | None, scale_range: list[float] | None
) -> LocateConfig:
    config = LocateConfig.from_toml(config_file) if config_file else LocateConfig()
    if scale_range is not None:
        config = dataclasses.replace(
            config,
            matching=dataclasses.replace(
                config.matching, scale_range=(scale_range[0], scale_range[1])
            ),
        )
    return config


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument(
        "sample", nargs="?", help="sample directory to process, e.g. C-36"
    )
    target.add_argument(
        "--all", action="store_true", help="process every map under the data root"
    )
    parser.add_argument(
        "--data-root",
        type=Path,
        help=f"the server's data root (default: {ENV_PREFIX}DATA_ROOT)",
    )
    parser.add_argument(
        "--allow-mixed-basenames",
        action="store_true",
        help="scan as SPECTRA_INSPECTOR_DB_ALLOW_MIXED_BASENAMES=true does",
    )
    parser.add_argument(
        "--overwrite", action="store_true", help="redo maps already registered"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="list each mosaic and its maps, and register nothing",
    )
    parser.add_argument(
        "--find-bmps",
        action="store_true",
        help="register every .bmp below SAMPLE, map or not (not with --all)",
    )
    parser.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="PATTERN",
        help="leave out paths matching PATTERN, relative to the data root, in "
        "scan_exclude.yaml syntax; repeat for more patterns",
    )
    parser.add_argument(
        "--config", type=Path, help="mosaic-inset-mapper configuration (TOML)"
    )
    parser.add_argument(
        "--scale-range",
        type=float,
        nargs=2,
        metavar=("MIN", "MAX"),
        help="mosaic pixels per BSE pixel to search",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=1,
        metavar="N",
        help="mosaics to process at once (default: 1)",
    )
    parser.add_argument(
        "--report",
        type=Path,
        metavar="PATH",
        help=f"write a PowerPoint report: a .pptx file, or a directory for "
        f"<sample>{REPORT_SUFFIX} (one per mosaic with --all)",
    )
    parser.add_argument(
        "--report-max-px",
        type=int,
        default=2000,
        metavar="N",
        help="long edge, in pixels, of the report's mosaics and overlays "
        "(default: 2000)",
    )
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args(argv)

    spectraLogger.setLevel(args.log_level.upper())
    logging.getLogger().setLevel(args.log_level.upper())

    data_root: Path | None = args.data_root
    allow_mixed_basenames: bool = args.allow_mixed_basenames
    if data_root is None or not allow_mixed_basenames:
        settings = Settings(_env_file=SERVER_ENV_FILE)  # type: ignore[call-arg]
        if data_root is None:
            data_root = Path(settings.data_root)
        allow_mixed_basenames = (
            allow_mixed_basenames or settings.db_allow_mixed_basenames
        )
    if args.workers < 1:
        parser.error(f"--workers must be at least 1, got {args.workers}")
    if args.find_bmps and args.all:
        parser.error("--find-bmps takes a single sample, not --all")
    if args.report and args.dry_run:
        parser.error("--report needs a run, not --dry-run")
    if args.report_max_px < 1:
        parser.error(f"--report-max-px must be at least 1, got {args.report_max_px}")
    if not data_root.is_dir():
        parser.error(f"data root is not a directory: {data_root}")

    try:
        config = build_config(args.config, args.scale_range)
    except (OSError, TypeError, ValueError) as err:
        parser.error(f"configuration: {err}")

    sample_dir: Path | None = None
    if not args.all:
        try:
            sample_dir = resolve_sample_dir(args.sample, data_root)
        except ValueError as err:
            parser.error(str(err))

    outcomes: Outcomes = defaultdict(list)
    exclusions = build_exclusions(data_root, args.exclude)
    if args.find_bmps:
        assert sample_dir is not None
        entries = find_bmps(sample_dir, exclusions, data_root)
        found = f"{len(entries)} .bmp images"
    else:
        filesets = scan_filesets(data_root, sample_dir, allow_mixed_basenames)
        entries = entries_from_filesets(filesets, exclusions, data_root, outcomes)
        found = f"{len(entries) + len(outcomes.get('no bmp', []))} maps"
    groups = group_by_mosaic(entries, data_root, outcomes)
    spectraLogger.info(
        "%s found, %d with a mosaic, under %d mosaics",
        found,
        sum(len(e) for e in groups.values()),
        len(groups),
    )

    if args.dry_run:
        for mosaic in sorted(groups):
            print(_relative(mosaic, data_root))
            for entry in groups[mosaic]:
                print(f"  {entry.name}: {_relative(entry.bmp, data_root)}")
        return 0

    _merge(outcomes, run(groups, config, data_root, args.overwrite, args.workers))

    summary = ", ".join(
        f"{len(maps)} {what}" for what, maps in sorted(outcomes.items())
    )
    spectraLogger.info("done: %s", summary or "nothing to do")
    print_misses(outcomes)
    report_ok = True
    if args.report:
        report_ok = write_reports(
            args.report.expanduser(),
            groups,
            sample_dir,
            outcomes,
            data_root,
            args.report_max_px,
        )
    failures = ("unreadable mosaic", "unreadable bmp", "write failed", "worker failed")
    return 1 if any(outcomes.get(f) for f in failures) or not report_ok else 0


if __name__ == "__main__":
    sys.exit(main())
