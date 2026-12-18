# /// script
# requires-python = ">=3.12"
# dependencies = [
#   "mosaic-inset-mapper",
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

``--workers N`` processes N mosaics at once, each in its own process holding
its mosaic in memory. A mosaic and all of its maps are one task, so this
speeds up ``--all`` but not a sample with a single mosaic.

Run it with uv from anywhere in the repository; uv builds an environment with
the mapper and this checkout's server package from the header above::

    uv run scripts/match_bse_to_mosaic.py C-36
    uv run scripts/match_bse_to_mosaic.py --all
    uv run scripts/match_bse_to_mosaic.py C-36 --dry-run
    uv run scripts/match_bse_to_mosaic.py C-2 --find-bmps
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
import json
import logging
import os
import sys
from collections import defaultdict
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
    failures = ("unreadable mosaic", "unreadable bmp", "write failed", "worker failed")
    return 1 if any(outcomes.get(f) for f in failures) else 0


if __name__ == "__main__":
    sys.exit(main())
