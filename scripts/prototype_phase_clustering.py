# /// script
# requires-python = ">=3.12"
# dependencies = [
#   "hyperspy>=2.6,<2.7",
#   "matplotlib>=3.10",
#   "numpy>=2.2",
#   "rosettasciio>=0.16",
#   "scikit-learn>=1.6",
#   "scipy>=1.15",
# ]
# ///
"""Prototype: how many spectral groups does an EDAX map support?

Groups the pixels of a map by spectrum (Poisson-weighted PCA, then k-means, both
through HyperSpy) and measures how repeatable the groups are. Standalone: the
dependencies are declared above and nothing is imported from the server.

Run ``prepare`` once, then the others in any order::

    uv run scripts/prototype_phase_clustering.py prepare
    uv run scripts/prototype_phase_clustering.py cluster --k 6 --seed 0
    uv run scripts/prototype_phase_clustering.py stability --test pixels
    uv run scripts/prototype_phase_clustering.py stability --test blocks
    uv run scripts/prototype_phase_clustering.py stability --test split

``prepare`` sums the energy channels into bins, drops everything outside
``--min-kev`` / ``--max-kev`` and caches the result. The default range leaves out
the noise peak, and with it C K, which sits on the noise peak's shoulder.

``cluster`` makes one set of groups, with a map and a spectrum for each.

``stability`` repeats the clustering for several k and compares the label maps:

pixels
    Fit on every pixel, changing only the random seed. Does k-means settle on
    one answer?
blocks
    Fit on sums over square blocks of pixels, then label every pixel, changing
    only the seed. Are low counts what makes ``pixels`` unstable?
split
    Deal each pixel's counts at random into two halves and cluster the halves
    separately. Are the groups in the data, or fitted to its noise? Pessimistic,
    because each half has only half the counts.

Agreement between two maps is the adjusted Rand index (ARI): 1 is identical and 0
is chance. One ARI can hide a solid group among unstable ones, so each group also
gets an overlap score: its pixels in both maps divided by its pixels in either.
Groups are numbered by size, largest first, so group 2 at one k is unrelated to
group 2 at another.

Results go to a new folder per run under ``--out``; only ``prepare`` overwrites,
and only its own cache.
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import sys
import time
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime
from importlib.metadata import version
from itertools import combinations
from pathlib import Path
from typing import Any

import matplotlib as mpl

mpl.use("Agg")

import hyperspy.api as hs
import matplotlib.pyplot as plt
import numpy as np
import numpy.typing as npt
from matplotlib.colors import ListedColormap
from rsciio import edax
from scipy.optimize import linear_sum_assignment
from sklearn.metrics import adjusted_rand_score

log = logging.getLogger("phase_clustering")

DATA_DIR = Path.home() / "data" / "extractacomp_"
DEFAULT_INPUT = (
    DATA_DIR / "TorresSamplesFromBox" / "C-6" / "Proprietary EDAX Files" / "C-6.spd"
)
DEFAULT_OUT = DATA_DIR / "phase_clustering"

ROWS_PER_READ = 16
PIXELS_PER_ASSIGN = 100_000
TARGET_ARI = 0.9

# K-alpha energies in keV
LINES = {
    "O": 0.525,
    "Na": 1.041,
    "Mg": 1.254,
    "Al": 1.487,
    "Si": 1.740,
    "P": 2.013,
    "S": 2.307,
    "Cl": 2.622,
    "K": 3.313,
    "Ca": 3.691,
    "Ti": 4.509,
    "Cr": 5.412,
    "Mn": 5.895,
    "Fe": 6.399,
    "Ni": 7.472,
}
LINE_HALF_WIDTH = 0.06

INK = "#191919"
MUTED = "#666666"
GRID = "#e4e4e4"
BLUE = "#257de0"

IntArray = npt.NDArray[np.integer[Any]]
FloatArray = npt.NDArray[np.floating[Any]]


@dataclass(frozen=True)
class RawCube:
    data: IntArray
    """(row, column, channel), memory-mapped."""
    kev_per_channel: float
    kev_offset: float

    @property
    def energy(self) -> FloatArray:
        return self.kev_offset + self.kev_per_channel * np.arange(self.data.shape[2])


@dataclass(frozen=True)
class Prepared:
    counts: IntArray
    """(row, column, energy bin), kept bins only."""
    meta: dict[str, Any]

    @property
    def map_shape(self) -> tuple[int, int]:
        return self.counts.shape[0], self.counts.shape[1]

    @property
    def flat(self) -> IntArray:
        return self.counts.reshape(-1, self.counts.shape[2])


@dataclass(frozen=True)
class Grouping:
    labels: npt.NDArray[np.uint8]
    """One label per row of the fitted data, 0 being the largest group."""
    centres: FloatArray
    inertia: float


def open_cube(spd: Path) -> RawCube:
    ipr = spd.with_suffix(".ipr")
    ds = edax.file_reader(spd, ipr_fname=ipr if ipr.exists() else None, lazy=True)[0]
    header = ds["original_metadata"]["spd_header"]
    energy_axis = ds["axes"][-1]
    data = np.memmap(
        spd,
        mode="r",
        dtype=f"u{int(header['countBytes'])}",
        # np.memmap's arithmetic overflows on the header's uint32 past 4 GiB
        offset=int(header["dataOffset"]),
        shape=(int(header["nLines"]), int(header["nPoints"]), int(header["nChannels"])),
    )
    return RawCube(data, float(energy_axis["scale"]), float(energy_axis["offset"]))


def iter_rows(cube: RawCube) -> Iterator[tuple[slice, IntArray]]:
    for start in range(0, cube.data.shape[0], ROWS_PER_READ):
        rows = slice(start, min(start + ROWS_PER_READ, cube.data.shape[0]))
        yield rows, np.asarray(cube.data[rows])


def prepared_dir(args: argparse.Namespace) -> Path:
    return Path(args.out / args.input.stem / f"prepared-{args.bin_ev:g}eV")


def load_prepared(args: argparse.Namespace) -> Prepared:
    folder = prepared_dir(args)
    if not (folder / "meta.json").exists():
        msg = f"No prepared data in {folder}; run prepare first with the same --input, --bin-ev and --out."
        raise SystemExit(msg)
    meta = json.loads((folder / "meta.json").read_text())
    if meta["input"] != str(args.input):
        msg = f"{folder} was prepared from {meta['input']}, not {args.input}; rerun prepare."
        raise SystemExit(msg)
    return Prepared(np.load(folder / "counts.npy"), meta)


def new_run_dir(args: argparse.Namespace, name: str, prepared: Prepared) -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    folder = Path(args.out / args.input.stem / f"{stamp}-{name}")
    folder.mkdir(parents=True)
    settings = {
        "arguments": {k: v for k, v in vars(args).items() if k != "func"},
        "prepared": prepared.meta,
        "versions": {p: version(p) for p in ("hyperspy", "scikit-learn", "numpy")},
    }
    (folder / "settings.json").write_text(json.dumps(settings, indent=2, default=str))
    return folder


def decompose(counts: IntArray, components: int) -> Any:
    """Poisson-weighted PCA of (observation, energy bin) counts."""
    signal = hs.signals.Signal1D(counts.astype(np.float32))
    signal.decomposition(
        normalize_poissonian_noise=True,
        algorithm="SVD",
        output_dimension=components,
        # the default switches to a randomised solver for finer energy bins,
        # which would add a second source of run-to-run variation
        svd_solver="full",
        print_info=False,
    )
    return signal


def by_size(labels: IntArray, k: int) -> tuple[npt.NDArray[np.uint8], IntArray]:
    """Renumber labels largest group first; also return the old label of each."""
    order = np.argsort(-np.bincount(labels, minlength=k), kind="stable")
    rank = np.empty(k, dtype=np.uint8)
    rank[order] = np.arange(k, dtype=np.uint8)
    return rank[labels], order


def group(signal: Any, k: int, seed: int, args: argparse.Namespace) -> Grouping:
    model = signal.cluster_analysis(
        cluster_source="decomposition",
        number_of_components=args.components,
        # HyperSpy documents "norm" as the default but does no scaling without it
        preprocessing="norm",
        algorithm="kmeans",
        n_clusters=k,
        n_init=args.restarts,
        random_state=seed,
        return_info=True,
    )
    labels, order = by_size(model.labels_, k)
    return Grouping(labels, model.cluster_centers_[order], float(model.inertia_))


def assign(
    counts: IntArray, signal: Any, fitted_totals: FloatArray, centres: FloatArray
) -> npt.NDArray[np.uint8]:
    """Label observations that were not part of the fit by their nearest centre.

    HyperSpy weights each energy bin by 1/sqrt(total), then multiplies the factors
    by sqrt(total) afterwards. Projecting new counts into the fitted space needs the
    weight once for the counts and once to undo that, hence the division by the
    total. The weight per observation cancels when the scores are normalised.
    """
    projection = signal.learning_results.factors / fitted_totals[:, None]
    half_norms = (centres**2).sum(axis=1) / 2
    labels = np.empty(len(counts), dtype=np.uint8)
    for start in range(0, len(counts), PIXELS_PER_ASSIGN):
        part = slice(start, start + PIXELS_PER_ASSIGN)
        scores = counts[part] @ projection
        norms = np.linalg.norm(scores, axis=1, keepdims=True)
        scores /= np.where(norms == 0, 1, norms)
        labels[part] = np.argmax(scores @ centres.T - half_norms, axis=1)
    return labels


def sum_blocks(counts: IntArray, size: int) -> IntArray:
    """Sum (row, column, bin) over size x size pixels; edge blocks may be smaller."""
    rows = np.add.reduceat(
        counts, np.arange(0, counts.shape[0], size), axis=0, dtype=np.uint32
    )
    return np.add.reduceat(rows, np.arange(0, counts.shape[1], size), axis=1)


def overlap_counts(a: IntArray, b: IntArray, k: int) -> IntArray:
    """Pixels shared by group i of a and group j of b, as a (k, k) table."""
    return np.bincount(a.astype(np.int64) * k + b, minlength=k * k).reshape(k, k)


def overlap_scores(a: IntArray, b: IntArray, k: int) -> FloatArray:
    shared = overlap_counts(a, b, k)
    either = shared.sum(axis=1)[:, None] + shared.sum(axis=0)[None, :] - shared
    return shared / np.maximum(either, 1)


def match_groups(reference: IntArray, labels: IntArray, k: int) -> IntArray:
    """The group of labels that corresponds to each group of reference."""
    return linear_sum_assignment(-overlap_scores(reference, labels, k))[1]


def group_stability(
    reference: IntArray, pairs: Sequence[tuple[IntArray, IntArray]], k: int
) -> FloatArray:
    """Overlap score of each reference group in each pair, as (pair, group).

    The two maps of a pair are compared with each other; the reference only says
    which of their groups belong together.
    """
    scores = np.empty((len(pairs), k))
    for i, (a, b) in enumerate(pairs):
        in_a, in_b = match_groups(reference, a, k), match_groups(reference, b, k)
        scores[i] = overlap_scores(a, b, k)[in_a, in_b]
    return scores


def group_spectra(
    cube: RawCube, label_maps: dict[int, IntArray]
) -> dict[int, IntArray]:
    """Sum the original channels over each group, for several maps in one pass."""
    channels = cube.data.shape[2]
    spectra = {k: np.zeros((k, channels), dtype=np.uint64) for k in label_maps}
    for rows, block in iter_rows(cube):
        pixels = block.reshape(-1, channels)
        for k, label_map in label_maps.items():
            labels = label_map[rows].ravel()
            for g in np.unique(labels):
                spectra[k][g] += pixels[labels == g].sum(axis=0, dtype=np.uint64)
    return spectra


def window_mean(
    spectrum: FloatArray, energy: FloatArray, lo: float, hi: float
) -> float:
    return float(spectrum[(energy >= lo) & (energy < hi)].mean())


def main_peaks(spectrum: IntArray, energy: FloatArray, top: int = 4) -> list[str]:
    """Elements with the tallest lines above the local background."""
    values = spectrum.astype(float)
    heights = {}
    for element, line in LINES.items():
        peak = window_mean(values, energy, line - 0.02, line + 0.02)
        background = (
            window_mean(values, energy, line - 0.13, line - 0.10)
            + window_mean(values, energy, line + 0.10, line + 0.13)
        ) / 2
        if peak - background > max(5 * np.sqrt(peak / 8), 0.1 * background):
            heights[element] = peak - background
    return sorted(heights, key=lambda e: -heights[e])[:top]


def enriched(
    spectrum: IntArray, whole_map: IntArray, energy: FloatArray, meta: dict[str, Any]
) -> list[tuple[str, float]]:
    """Elements whose share of the counts is at least 1.25x the map average.

    Shares are raw counts in a window around the line, background included.
    """
    used = (energy >= meta["min_kev"]) & (energy < meta["max_kev"])
    if not spectrum[used].any():
        return []
    ratios = []
    for element, line in LINES.items():
        window = np.abs(energy - line) <= LINE_HALF_WIDTH
        average = whole_map[window].sum() / whole_map[used].sum()
        share = spectrum[window].sum() / spectrum[used].sum()
        if average > 0 and share / average >= 1.25:
            ratios.append((element, float(share / average)))
    return sorted(ratios, key=lambda r: -r[1])[:3]


def write_csv(path: Path, rows: Sequence[dict[str, Any]]) -> None:
    with path.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def describe_groups(
    labels: IntArray, spectra: IntArray, energy: FloatArray, meta: dict[str, Any]
) -> list[dict[str, Any]]:
    k = len(spectra)
    whole_map = spectra.sum(axis=0)
    sizes = np.bincount(labels.ravel(), minlength=k)
    return [
        {
            "k": k,
            "group": g + 1,
            "pixels": int(sizes[g]),
            "percent": round(100 * sizes[g] / labels.size, 3),
            "main_peaks": " ".join(main_peaks(spectra[g], energy)),
            "enriched": " ".join(
                f"{e}x{r:.1f}" for e, r in enriched(spectra[g], whole_map, energy, meta)
            ),
        }
        for g in range(k)
    ]


def style_axes(ax: Any) -> None:
    ax.spines[["top", "right"]].set_visible(False)
    ax.spines[["left", "bottom"]].set_color(MUTED)
    ax.tick_params(colors=MUTED, labelcolor=INK)
    ax.grid(axis="y", color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)


def save(fig: Any, path: Path) -> None:
    fig.savefig(path, dpi=150, facecolor="white", bbox_inches="tight")
    plt.close(fig)


def plot_group_maps(
    path: Path, labels: IntArray, rows: Sequence[dict[str, Any]], title: str
) -> None:
    """One panel per group: more than a few colours in one map can't be told apart."""
    columns = min(4, len(rows))
    n_rows = -(-len(rows) // columns)
    aspect = labels.shape[0] / labels.shape[1]
    fig, axes = plt.subplots(
        n_rows,
        columns,
        figsize=(3.6 * columns, (3.6 * aspect + 0.65) * n_rows),
        squeeze=False,
        layout="constrained",
    )
    for ax in axes.flat:
        ax.set_axis_off()
    for ax, row in zip(axes.flat, rows, strict=False):
        ax.imshow(
            labels == row["group"] - 1,
            cmap=ListedColormap(["#ededed", BLUE]),
            vmin=0,
            vmax=1,
            interpolation="antialiased",
        )
        text = f"{row['group']}: {row['percent']:.3g}%  {row['main_peaks']}"
        if "overlap_mean" in row:
            text += f"\noverlap {row['overlap_mean']:.2f}"
        elif row["enriched"]:
            text += f"\nhigh in {row['enriched']}"
        ax.set_title(text, fontsize=9, color=INK, loc="left")
    fig.suptitle(title, fontsize=11, color=INK)
    save(fig, path)


def plot_group_spectra(
    path: Path,
    spectra: IntArray,
    rows: Sequence[dict[str, Any]],
    energy: FloatArray,
    meta: dict[str, Any],
) -> None:
    used = (energy >= meta["min_kev"]) & (energy < min(meta["max_kev"], 8.0))
    whole_map = spectra.sum(axis=0)[used]
    fig, axes = plt.subplots(
        len(spectra),
        1,
        figsize=(10, 1.5 * len(spectra) + 0.6),
        sharex=True,
        sharey=True,
        squeeze=False,
        layout="constrained",
    )
    for ax, spectrum, row in zip(axes.flat, spectra, rows, strict=True):
        style_axes(ax)
        ax.plot(
            energy[used],
            whole_map / whole_map.sum(),
            color="#a8a8a8",
            lw=1,
            label="Map",
        )
        values = spectrum[used].astype(float)
        ax.plot(
            energy[used],
            values / max(values.sum(), 1),
            color=BLUE,
            lw=1.2,
            label="Group",
        )
        ax.set_yscale("log")
        ax.set_ylim(1e-5, 0.1)
        ax.set_title(
            f"{row['group']}: {row['percent']:.3g}%", fontsize=9, color=INK, loc="left"
        )
        for element in row["main_peaks"].split():
            ax.annotate(
                element,
                (LINES[element], 1),
                xycoords=("data", "axes fraction"),
                ha="center",
                va="top",
                fontsize=8,
                color=INK,
            )
    axes[0, 0].legend(frameon=False, fontsize=8, ncols=2, loc="upper right")
    axes[-1, 0].set_xlabel("Energy (keV)", color=INK)
    fig.supylabel("Share of counts (log scale)", fontsize=10, color=INK)
    save(fig, path)


def plot_ari(path: Path, scores: Sequence[dict[str, Any]], title: str) -> None:
    ks = sorted({row["k"] for row in scores})
    by_k = [[row["ari"] for row in scores if row["k"] == k] for k in ks]
    fig, ax = plt.subplots(figsize=(7, 4.2), layout="constrained")
    style_axes(ax)
    ax.axhline(TARGET_ARI, color=MUTED, lw=1, ls="--")
    ax.annotate(
        f"target {TARGET_ARI}",
        (1, TARGET_ARI),
        xycoords=("axes fraction", "data"),
        xytext=(0, 3),
        textcoords="offset points",
        ha="right",
        fontsize=8,
        color=MUTED,
    )
    for k, values in zip(ks, by_k, strict=True):
        ax.scatter([k] * len(values), values, s=24, color=BLUE, alpha=0.35, lw=0)
    ax.plot(ks, [np.mean(v) for v in by_k], color=BLUE, lw=2, marker="o", ms=8)
    ax.set_xticks(ks)
    ax.set_ylim(min(0, *(min(v) for v in by_k)), 1.04)
    ax.set_xlabel("Number of groups (k)", color=INK)
    ax.set_ylabel("Adjusted Rand index", color=INK)
    ax.set_title(
        f"{title}\nline: mean; faint dots: each pair of maps",
        fontsize=10,
        color=INK,
        loc="left",
    )
    save(fig, path)


def plot_group_stability(
    path: Path, rows: Sequence[dict[str, Any]], title: str
) -> None:
    ks = sorted({row["k"] for row in rows})
    fig, ax = plt.subplots(figsize=(1.1 * len(ks) + 2, 4.6), layout="constrained")
    style_axes(ax)
    for i, k in enumerate(ks):
        groups = [row for row in rows if row["k"] == k]
        offsets = np.linspace(-0.36, 0.36, len(groups)) if len(groups) > 1 else [0]
        for offset, row in zip(offsets, groups, strict=True):
            ax.vlines(
                i + offset, row["overlap_min"], row["overlap_max"], color=BLUE, lw=1
            )
            ax.scatter(i + offset, row["overlap_mean"], s=36, color=BLUE, zorder=3)
            ax.annotate(
                str(row["group"]),
                (i + offset, row["overlap_max"]),
                xytext=(0, 5),
                textcoords="offset points",
                ha="center",
                fontsize=7,
                color=INK,
            )
    ax.set_xticks(range(len(ks)), [str(k) for k in ks])
    ax.set_ylim(0, 1.08)
    ax.set_xlabel("Number of groups (k)", color=INK)
    ax.set_ylabel("Overlap of matched groups", color=INK)
    ax.set_title(
        f"{title}\none dot per group, 1 = largest; bar: range over pairs of maps",
        fontsize=10,
        color=INK,
        loc="left",
    )
    save(fig, path)


def plot_sum_spectrum(
    path: Path, spectrum: IntArray, energy: FloatArray, meta: dict[str, Any]
) -> None:
    fig, ax = plt.subplots(figsize=(10, 3.8), layout="constrained")
    style_axes(ax)
    lo, hi = meta["min_kev"], meta["max_kev"]
    for start, stop in ((energy[0], lo), (hi, energy[-1])):
        ax.axvspan(start, stop, color="#ededed", lw=0)
    ax.plot(energy, np.maximum(spectrum, 0.5), color=BLUE, lw=1.2)
    for element, line in LINES.items():
        ax.annotate(
            element,
            (line, 1),
            xycoords=("data", "axes fraction"),
            ha="center",
            va="top",
            fontsize=8,
            color=INK,
        )
    ax.set_yscale("log")
    ax.set_xlim(energy[0], energy[-1])
    ax.set_xlabel("Energy (keV)", color=INK)
    ax.set_ylabel("Counts per channel (log scale)", color=INK)
    ax.set_title(
        f"Whole-map spectrum; shaded = dropped (kept {lo:g}-{hi:g} keV)\n",
        fontsize=10,
        color=INK,
        loc="left",
    )
    save(fig, path)


def plot_scree(path: Path, ratios: FloatArray, components: int) -> None:
    shown = ratios[:40]
    index = np.arange(1, len(shown) + 1)
    fig, ax = plt.subplots(figsize=(7, 4), layout="constrained")
    style_axes(ax)
    ax.axvline(components + 0.5, color=MUTED, lw=1, ls="--")
    ax.annotate(
        f"{components} components kept",
        (components + 0.5, 1),
        xycoords=("data", "axes fraction"),
        xytext=(4, -2),
        textcoords="offset points",
        va="top",
        fontsize=8,
        color=MUTED,
    )
    ax.scatter(index, shown, s=36, color=BLUE)
    ax.set_yscale("log")
    ax.set_xlabel("Component", color=INK)
    ax.set_ylabel("Share of variance (log scale)", color=INK)
    ax.set_title(
        "PCA: useful components sit above the flat tail",
        fontsize=10,
        color=INK,
        loc="left",
    )
    save(fig, path)


def run_prepare(args: argparse.Namespace) -> None:
    cube = open_cube(args.input)
    n_rows, n_columns, n_channels = cube.data.shape
    ev_per_channel = 1000 * cube.kev_per_channel
    factor = round(args.bin_ev / ev_per_channel)
    if factor < 1 or not np.isclose(factor * ev_per_channel, args.bin_ev):
        msg = (
            f"--bin-ev must be a multiple of the channel width, {ev_per_channel:g} eV."
        )
        raise SystemExit(msg)

    def channel(kev: float) -> int:
        index = round((kev - cube.kev_offset) / cube.kev_per_channel)
        return min(max(index, 0), n_channels)

    first = channel(args.min_kev)
    bins = (channel(args.max_kev) - first) // factor
    if bins <= args.components:
        msg = f"Only {bins} energy bins between --min-kev and --max-kev."
        raise SystemExit(msg)
    last = first + bins * factor

    binned_max = int(np.iinfo(cube.data.dtype).max) * factor
    counts = np.empty((n_rows, n_columns, bins), dtype=np.min_scalar_type(binned_max))
    spectrum = np.zeros(n_channels, dtype=np.uint64)
    for rows, block in iter_rows(cube):
        spectrum += block.sum(axis=(0, 1), dtype=np.uint64)
        kept = block[:, :, first:last].reshape(*block.shape[:2], bins, factor)
        counts[rows] = kept.sum(axis=3, dtype=counts.dtype)

    flat = counts.reshape(-1, bins)
    per_pixel = flat.sum(axis=1, dtype=np.int64)
    if (empty := int((per_pixel == 0).sum())) > 0:
        log.warning("%d pixels have no counts in range", empty)
    if not flat.any(axis=0).all():
        msg = "Some energy bins have no counts anywhere; lower --max-kev."
        raise SystemExit(msg)

    meta = {
        "input": str(args.input),
        "map_shape": [n_rows, n_columns],
        "bin_ev": args.bin_ev,
        "bins": bins,
        "min_kev": cube.kev_offset + first * cube.kev_per_channel,
        "max_kev": cube.kev_offset + last * cube.kev_per_channel,
        "counts_per_pixel_all_channels": float(spectrum.sum()) / len(flat),
        "counts_per_pixel_kept": float(per_pixel.mean()),
    }
    folder = prepared_dir(args)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "meta.json").unlink(missing_ok=True)
    np.save(folder / "counts.npy", counts)
    log.info(
        "%d x %d pixels, %d bins of %g eV; kept %.0f of %.0f counts per pixel",
        n_rows,
        n_columns,
        bins,
        args.bin_ev,
        meta["counts_per_pixel_kept"],
        meta["counts_per_pixel_all_channels"],
    )

    log.info("decomposing")
    results = decompose(flat, bins).learning_results
    plot_sum_spectrum(folder / "sum_spectrum.png", spectrum, cube.energy, meta)
    plot_scree(folder / "scree.png", results.explained_variance_ratio, args.components)
    (folder / "meta.json").write_text(json.dumps(meta, indent=2))
    log.info("wrote %s", folder)


def run_cluster(args: argparse.Namespace) -> None:
    prepared = load_prepared(args)
    cube = open_cube(args.input)
    grouping = group(decompose(prepared.flat, args.components), args.k, args.seed, args)
    labels = grouping.labels.reshape(prepared.map_shape)
    log.info("clustered; summing the original spectra of each group")
    spectra = group_spectra(cube, {args.k: labels})[args.k]
    rows = describe_groups(labels, spectra, cube.energy, prepared.meta)

    folder = new_run_dir(args, f"cluster-k{args.k}-seed{args.seed}", prepared)
    np.savez_compressed(
        folder / "groups.npz", labels=labels, spectra=spectra, energy=cube.energy
    )
    write_csv(folder / "groups.csv", rows)
    title = f"{args.input.stem}: {args.k} groups, seed {args.seed}"
    plot_group_maps(folder / "maps.png", labels, rows, title)
    plot_group_spectra(
        folder / "spectra.png", spectra, rows, cube.energy, prepared.meta
    )
    for row in rows:
        log.info(
            "group %2d %6.2f%%  peaks %-14s high in %s",
            row["group"],
            row["percent"],
            row["main_peaks"],
            row["enriched"] or "-",
        )
    log.info("wrote %s", folder)


@dataclass(frozen=True)
class LabelRuns:
    """Label maps for one k: the pairs to compare, and the map to report."""

    reference: IntArray
    pairs: list[tuple[str, str, IntArray, IntArray]]


def seed_runs(prepared: Prepared, args: argparse.Namespace) -> dict[int, LabelRuns]:
    on_blocks = args.test == "blocks"
    fitted = prepared.flat
    if on_blocks:
        fitted = sum_blocks(prepared.counts, args.block_size).reshape(
            -1, prepared.counts.shape[2]
        )
    signal = decompose(fitted, args.components)
    totals = fitted.sum(axis=0, dtype=np.float64)

    runs = {}
    for k in args.k:
        groupings = [group(signal, k, seed, args) for seed in args.seeds]
        maps = [g.labels for g in groupings]
        if on_blocks:
            maps = [
                by_size(assign(prepared.flat, signal, totals, g.centres), k)[0]
                for g in groupings
            ]
        best = int(np.argmin([g.inertia for g in groupings]))
        pairs = [
            (f"seed{args.seeds[i]}", f"seed{args.seeds[j]}", maps[i], maps[j])
            for i, j in combinations(range(len(maps)), 2)
        ]
        runs[k] = LabelRuns(maps[best], pairs)
        log.info("k=%d clustered", k)
    return runs


def split_runs(prepared: Prepared, args: argparse.Namespace) -> dict[int, LabelRuns]:
    counts = prepared.flat
    signal = decompose(counts, args.components)
    runs = {
        k: LabelRuns(group(signal, k, args.seeds[0], args).labels, []) for k in args.k
    }
    log.info("reference groups clustered from all counts")
    for seed in args.seeds:
        first = np.random.default_rng(seed).binomial(counts, 0.5).astype(counts.dtype)
        halves = [decompose(h, args.components) for h in (first, counts - first)]
        for k in args.k:
            a, b = (group(half, k, seed, args).labels for half in halves)
            runs[k].pairs.append((f"split{seed}a", f"split{seed}b", a, b))
        log.info("split %d clustered", seed)
    return runs


TEST_TITLES = {
    "pixels": "fit on every pixel, different seeds",
    "blocks": "fit on pixel blocks, different seeds",
    "split": "two random halves of the counts",
}


def run_stability(args: argparse.Namespace) -> None:
    if args.test != "split" and len(args.seeds) < 2:
        msg = f"--test {args.test} compares seeds, so it needs at least two."
        raise SystemExit(msg)
    prepared = load_prepared(args)
    cube = open_cube(args.input)
    runs = (split_runs if args.test == "split" else seed_runs)(prepared, args)

    log.info("comparing maps and summing group spectra")
    references = {k: r.reference.reshape(prepared.map_shape) for k, r in runs.items()}
    spectra = group_spectra(cube, references)
    scores: list[dict[str, Any]] = []
    groups: list[dict[str, Any]] = []
    for k, run in runs.items():
        scores += [
            {"k": k, "a": a, "b": b, "ari": round(adjusted_rand_score(x, y), 4)}
            for a, b, x, y in run.pairs
        ]
        overlap = group_stability(run.reference, [(x, y) for *_, x, y in run.pairs], k)
        rows = describe_groups(references[k], spectra[k], cube.energy, prepared.meta)
        for g, row in enumerate(rows):
            row["overlap_mean"] = round(float(overlap[:, g].mean()), 4)
            row["overlap_min"] = round(float(overlap[:, g].min()), 4)
            row["overlap_max"] = round(float(overlap[:, g].max()), 4)
        groups += rows

    folder = new_run_dir(args, f"stability-{args.test}", prepared)
    write_csv(folder / "ari.csv", scores)
    write_csv(folder / "groups.csv", groups)
    np.savez_compressed(
        folder / "labels.npz",
        **{f"k{k}_reference": m for k, m in references.items()},
        **{
            f"k{k}_{name}": labels.reshape(prepared.map_shape)
            for k, run in runs.items()
            for a, b, x, y in run.pairs
            for name, labels in ((a, x), (b, y))
        },
    )
    title = f"{args.input.stem}: {TEST_TITLES[args.test]}"
    plot_ari(folder / "ari_vs_k.png", scores, title)
    plot_group_stability(folder / "group_overlap.png", groups, title)
    for k, label_map in references.items():
        plot_group_maps(
            folder / f"maps-k{k:02d}.png",
            label_map,
            [row for row in groups if row["k"] == k],
            f"{title}, k={k}",
        )

    for k in runs:
        ari = [row["ari"] for row in scores if row["k"] == k]
        solid = [r for r in groups if r["k"] == k and r["overlap_mean"] >= TARGET_ARI]
        log.info(
            "k=%-3d ARI mean %.2f (%.2f to %.2f); %d of %d groups overlap >= %.1f",
            k,
            np.mean(ari),
            min(ari),
            max(ari),
            len(solid),
            k,
            TARGET_ARI,
        )
    log.info("wrote %s", folder)


def group_count(text: str) -> int:
    value = int(text)
    if not 2 <= value <= 50:
        msg = "must be from 2 to 50"
        raise argparse.ArgumentTypeError(msg)
    return value


def positive(text: str) -> int:
    value = int(text)
    if value < 1:
        msg = "must be at least 1"
        raise argparse.ArgumentTypeError(msg)
    return value


def option_group(title: str) -> tuple[argparse.ArgumentParser, Any]:
    """A parser holding one titled group, to share as a parent and to print alone."""
    parser = argparse.ArgumentParser(
        add_help=False,
        usage=argparse.SUPPRESS,
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    return parser, parser.add_argument_group(title)


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    common, options = option_group("options for every command")
    options.add_argument(
        "--input", type=Path, default=DEFAULT_INPUT, help="the map's .spd file"
    )
    options.add_argument(
        "--out", type=Path, default=DEFAULT_OUT, help="folder for results"
    )
    options.add_argument(
        "--bin-ev", type=float, default=50.0, help="energy bin width in eV"
    )
    options.add_argument(
        "--components", type=positive, default=10, help="PCA components to keep"
    )

    clustering, options = option_group("options for cluster and stability")
    options.add_argument(
        "--restarts",
        type=positive,
        default=10,
        help="k-means starts per run; the best is kept",
    )

    prepare, options = option_group("options for prepare")
    options.add_argument(
        "--min-kev", type=float, default=0.35, help="drop energies below this"
    )
    options.add_argument(
        "--max-kev", type=float, default=12.0, help="drop energies above this"
    )

    cluster, options = option_group("options for cluster")
    options.add_argument("--k", type=group_count, default=6, help="number of groups")
    options.add_argument("--seed", type=int, default=0, help="random seed")

    stability, options = option_group("options for stability")
    options.add_argument(
        "--test",
        choices=list(TEST_TITLES),
        required=True,
        default=argparse.SUPPRESS,
        help="what to vary (required)",
    )
    options.add_argument(
        "--k",
        type=group_count,
        nargs="+",
        default=[3, 4, 5, 6, 8, 10, 12],
        help="numbers of groups to try",
    )
    options.add_argument(
        "--seeds", type=int, nargs="+", default=[0, 1, 2, 3, 4], help="random seeds"
    )
    options.add_argument(
        "--block-size",
        type=positive,
        default=4,
        help="block edge in pixels, for --test blocks",
    )

    groups = (common, prepare, cluster, stability, clustering)
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="\n".join(group.format_help() for group in groups),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    commands = parser.add_subparsers(required=True, metavar="COMMAND")
    for name, func, parents, summary in (
        (
            "prepare",
            run_prepare,
            [prepare, common],
            "bin the cube and plot its spectrum and PCA",
        ),
        (
            "cluster",
            run_cluster,
            [cluster, clustering, common],
            "make one set of groups",
        ),
        (
            "stability",
            run_stability,
            [stability, clustering, common],
            "measure how repeatable the groups are",
        ),
    ):
        commands.add_parser(
            name,
            parents=parents,
            description=summary,
            help=summary,
            formatter_class=argparse.ArgumentDefaultsHelpFormatter,
        ).set_defaults(func=func)

    args = parser.parse_args(argv)
    args.input = args.input.expanduser().resolve()
    args.out = args.out.expanduser().resolve()
    if not args.input.is_file():
        parser.error(f"no such file: {args.input}")
    return args


def main() -> int:
    logging.basicConfig(format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    log.setLevel(logging.INFO)
    args = parse_args()
    start = time.perf_counter()
    args.func(args)
    log.info("done in %.0f s", time.perf_counter() - start)
    return 0


if __name__ == "__main__":
    sys.exit(main())
