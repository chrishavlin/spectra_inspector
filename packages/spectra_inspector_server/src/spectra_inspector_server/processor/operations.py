"""Reductions of on-disk EDAX datasets into serializeable results.

Every public method of :class:`OperationEDAXStateHandler` is dispatched by name
off the request queue in ``main.py`` (``queueOpsItem.ops_func``), so a rename
here is a change to how endpoints call in.

With a :class:`~spectra_inspector_server.processor.derived_data.DerivedDataStore`
attached, the two whole-cube reductions (the summed image and the spectrum)
answer full-extent requests from the store when they can and write to it when
they cannot. A region request (a box short of the full extent, or a polygon)
is answered from the fileset's spectral block pyramid when the store holds
one (``processor/pyramid.py``), and otherwise, as before, summed off the cube
as if there were no store.
"""

from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
import numpy.typing as npt

from spectra_inspector_server._file_tree_handling import EDAXPathHandler
from spectra_inspector_server._logging import spectraLogger
from spectra_inspector_server.model import (
    CombinedMetadata,
    EDAX_axis,
    EDAX_raw_ds,
    MetadataModel,
    Spectrum1d,
    raveledImage,
    renderedImage,
)
from spectra_inspector_server.processor._images import render_image
from spectra_inspector_server.processor._polygon import Vertex, polygon_mask
from spectra_inspector_server.processor._reductions import (
    accumulator_dtype,
    chunk_bounds,
    fast_accumulator_limit,
)
from spectra_inspector_server.processor.derived_data import (
    OP_IMAGE,
    OP_SPECTRUM,
    DerivedDataStore,
)
from spectra_inspector_server.processor.utilities import _make_serializeable_dict

if TYPE_CHECKING:
    from collections.abc import Container

    from spectra_inspector_server.model import EDAX_file_set
    from spectra_inspector_server.processor.pyramid import SpectralPyramid

_DEFAULT_CHUNKSIZE = 128


class IndexRangeError(ValueError):
    """An index range that does not lie within its axis."""


def validate_index_range(
    index_range: tuple[int, int], size: int, axis: int
) -> tuple[int, int]:
    """The half-open ``(start, stop)`` range as given, checked to satisfy
    ``0 <= start <= stop <= size`` for an axis of ``size`` elements. A range
    past the axis is the caller's error, not something to clip: a box drawn
    out over the image's edge is clipped to it before it is asked for. An
    empty range (``start == stop``) is allowed and sums to nothing."""
    start, stop = (int(v) for v in index_range)
    if not 0 <= start <= stop <= size:
        msg = (
            f"index{axis} range ({start}, {stop}) must satisfy "
            f"0 <= start <= stop <= {size}"
        )
        raise IndexRangeError(msg)
    return start, stop


class OperationEDAXStateHandler:
    """Loads EDAX datasets on demand and reduces them for the API.

    Parameters
    ----------
    ph : EDAXPathHandler
        the path handler owning the database of available filesets
    allow_mock_files : bool, optional
        if True, the synthetic samples defined in ``_testing`` are accepted
        alongside those in the database, by default False. Only enabled when
        running under pytest.
    derived_data : DerivedDataStore | None, optional
        an on-disk store of full-extent results to read from and write to, and
        of pyramids to answer region spectra from, by default None, which
        computes everything.
    use_pyramids : bool, optional
        whether region spectra are answered from the store's pyramids at all,
        by default True (``SPECTRA_INSPECTOR_DERIVED_USE_PYRAMIDS``). False
        sums the cube for every region request.
    """

    def __init__(
        self,
        ph: EDAXPathHandler,
        allow_mock_files: bool = False,
        derived_data: DerivedDataStore | None = None,
        use_pyramids: bool = True,
    ) -> None:
        self.ph = ph
        self._allow_mock_files = allow_mock_files
        self._derived_data = derived_data
        self._use_pyramids = use_pyramids

    def _derived_fileset(
        self,
        sample_name: str,
        edax_ds: EDAX_raw_ds,
        index_ranges: list[tuple[int, int]],
    ) -> "EDAX_file_set | None":
        """The fileset to look ``sample_name`` up in the derived data store
        under, or None when the request is not a whole-map one, there is no
        store, or the sample is not a fileset on disk (the synthetic test
        samples)."""
        if self._derived_data is None:
            return None
        for axis, (start, stop) in enumerate(index_ranges):
            if (start, stop) != (0, edax_ds.axes_by_index[axis].size):
                return None
        return self.ph.get_sample_edax_file_names(sample_name)

    def _pyramid(self, sample_name: str) -> "SpectralPyramid | None":
        """The pyramid to answer a region request on ``sample_name`` from, or
        None when pyramids are switched off, there is no store, no up-to-date
        pyramid in it, or the sample is not a fileset on disk (the synthetic
        test samples)."""
        if not self._use_pyramids or self._derived_data is None:
            return None
        fileset = self.ph.get_sample_edax_file_names(sample_name)
        if fileset is None:
            return None
        return self._derived_data.load_pyramid(fileset)

    def _require_sample(self, sample_name: str, spectrum_only: bool = False) -> None:
        """Check that a sample can be loaded, raising if it cannot.

        Parameters
        ----------
        sample_name : str
            the sample name (the basename shared by an EDAX fileset, or of a
            standalone ``.spc``)
        spectrum_only : bool, optional
            look the name up among the ``.spc`` spectra rather than the maps,
            by default False

        Raises
        ------
        KeyError
            If the sample is in neither the database nor, when mock files are
            allowed, the set of synthetic test samples.
        """

        known: Container[str]
        if spectrum_only:
            known = self.ph.database.available_spectra
        else:
            known = self.ph.database.available_maps
        if sample_name in known:
            return

        if self._allow_mock_files:
            from spectra_inspector_server._testing import _on_disc_mock  # noqa: PLC0415

            if _on_disc_mock.is_mock(sample_name, spectrum_only=spectrum_only):
                return

        kind = "spectra" if spectrum_only else "datasets"
        msg = f"{sample_name} not in available {kind}"
        raise KeyError(msg)

    def _load(
        self,
        sample_name: str,
        metadata_only: bool = False,
        spectrum_only: bool = False,
    ) -> EDAX_raw_ds:
        self._require_sample(sample_name, spectrum_only=spectrum_only)
        return self.ph.load_edax(
            sample_name, metadata_only=metadata_only, spectrum_only=spectrum_only
        )

    def _cube(self, sample_name: str, edax_ds: EDAX_raw_ds) -> npt.NDArray[np.int64]:
        if edax_ds.data is None:
            msg = f"data is None for sample {sample_name}"
            raise ValueError(msg)
        return edax_ds.data

    @staticmethod
    def _index_ranges(
        edax_ds: EDAX_raw_ds, input_index_ranges: list[tuple[int, int] | None]
    ) -> tuple[list[tuple[int, int]], list[tuple[float, float]]]:

        valid_index_ranges: list[tuple[int, int]] = []
        physical_ranges: list[tuple[float, float]] = []
        for index_id, index_range in enumerate(input_index_ranges):
            size = edax_ds.axes_by_index[index_id].size
            valid_range: tuple[int, int]
            if index_range is None:
                valid_range = (0, size)
            else:
                valid_range = validate_index_range(index_range, size, index_id)
            valid_index_ranges.append(valid_range)
            physical_ranges.append(
                edax_ds.axis_range(index_id, valid_range[0], valid_range[1])
            )

        return valid_index_ranges, physical_ranges

    def _validate_index_ranges(
        self, sample_name: str, input_index_ranges: list[tuple[int, int] | None]
    ) -> tuple[
        list[tuple[int, int]], list[tuple[float, float]], dict[str, Any], dict[str, Any]
    ]:
        """Fill in unspecified index ranges and collect a sample's metadata.

        Parameters
        ----------
        sample_name : str
            the sample name (the basename shared by an EDAX fileset)
        input_index_ranges : list[tuple[int, int] | None]
            the (start, stop) index ranges to validate, ordered by axis. A
            None entry is replaced by the full extent of that axis.

        Returns
        -------
        tuple[list[tuple[int, int]], list[tuple[float, float]], dict, dict]
            ``(index_ranges, physical_ranges, metadata, original_metadata)``:
            the filled-in index ranges, the physical values those indices map
            to via the axis scaling, and serializeable copies of the dataset's
            two metadata dictionaries.
        """
        edax_ds = self._load(sample_name)
        valid_index_ranges, physical_ranges = self._index_ranges(
            edax_ds, input_index_ranges
        )

        md = _make_serializeable_dict(edax_ds.metadata)
        orig_md = _make_serializeable_dict(edax_ds.original_metadata)

        return valid_index_ranges, physical_ranges, md, orig_md

    def get_sample_axes(self, sample_name: str) -> list[EDAX_axis]:
        """The axis descriptions of a sample.

        Parameters
        ----------
        sample_name : str
            the sample name (the basename shared by an EDAX fileset)

        Returns
        -------
        list[EDAX_axis]
            a copy of the axes, ordered as they are in the data array:
            (index0, index1, energy channel).
        """
        return self._load(sample_name).axes.copy()

    def get_sample_image(self, path: str, max_size: int) -> renderedImage | None:
        """``path`` must already have been checked to be one of a sample's
        images."""
        return render_image(Path(path), max_size)

    def get_single_image(
        self,
        sample_name: str,
        channel_index: int | tuple[int, int],
        index0_range: tuple[int, int] | None = None,
        index1_range: tuple[int, int] | None = None,
    ) -> raveledImage:
        """A single-channel image of a sample, flattened for transport.

        Parameters
        ----------
        sample_name : str
            the sample name (the basename shared by an EDAX fileset)
        channel_index : int | tuple[int, int]
            the energy channel to image. A (start, stop) tuple selects a
            channel slice without reducing it, which yields a 3D result that
            ``raveledImage`` cannot describe -- callers pass a single index.
        index0_range : tuple[int, int] | None, optional
            (start, stop) index range along axis 0, by default None, which
            uses the full axis.
        index1_range : tuple[int, int] | None, optional
            (start, stop) index range along axis 1, by default None, which
            uses the full axis.

        Returns
        -------
        raveledImage
            the flattened image and the shape needed to restore it.
        """
        im = self.get_image(
            sample_name,
            channel_index=channel_index,
            index0_range=index0_range,
            index1_range=index1_range,
        )

        shp = im.shape
        im1d = im.ravel().tolist()
        return raveledImage(image=im1d, shape=shp)

    def get_image(
        self,
        sample_name: str,
        channel_index: int | tuple[int, int],
        index0_range: tuple[int, int] | None = None,
        index1_range: tuple[int, int] | None = None,
        edax_ds: Any | None = None,
    ) -> npt.NDArray[np.int64]:
        """A subset of a sample's data cube.

        The subset is sliced straight out of the memory mapped ``.spd``
        payload, so only the requested portion is read from disk.

        Parameters
        ----------
        sample_name : str
            the sample name (the basename shared by an EDAX fileset)
        channel_index : int | tuple[int, int]
            a single energy channel, or a (start, stop) channel range to keep
            as an axis of the result.
        index0_range : tuple[int, int] | None, optional
            (start, stop) index range along axis 0, by default None, which
            uses the full axis.
        index1_range : tuple[int, int] | None, optional
            (start, stop) index range along axis 1, by default None, which
            uses the full axis.
        edax_ds : Any | None, optional
            an already loaded ``EDAX_raw_ds`` to slice, by default None, in
            which case the sample is loaded here. Chunked callers pass one in
            to avoid re-loading the dataset for every chunk.

        Returns
        -------
        npt.NDArray[np.int64]
            the subset, of shape (n_index0, n_index1) for an integer
            ``channel_index`` or (n_index0, n_index1, n_channels) for a range.

        Raises
        ------
        TypeError
            If ``channel_index`` is neither an int nor a pair of ints.
        ValueError
            If the loaded dataset carries no data array.
        """

        if edax_ds is None:
            edax_ds = self._load(sample_name)
        else:
            self._require_sample(sample_name)

        valid_index_ranges, _ = self._index_ranges(
            edax_ds, [index0_range, index1_range]
        )

        channel_slice: int | slice
        if isinstance(channel_index, tuple):
            channel_slice = slice(channel_index[0], channel_index[1])
        elif isinstance(channel_index, int):
            channel_slice = channel_index
        else:
            msg = f"unexpected type for channel_index: must be int or (int, int), but {channel_index=}"  # type:ignore[unreachable]
            raise TypeError(msg)

        im_subset: npt.NDArray[np.int64] = self._cube(sample_name, edax_ds)[
            slice(valid_index_ranges[0][0], valid_index_ranges[0][1]),
            slice(valid_index_ranges[1][0], valid_index_ranges[1][1]),
            channel_slice,
        ]
        return im_subset

    def get_raveled_multi_channel_intensity_image(
        self,
        sample_name: str,
        channel_range: tuple[int, int],
        index0_range: tuple[int, int] | None = None,
        index1_range: tuple[int, int] | None = None,
        chunking_index: int = 0,
        chunksize: int = _DEFAULT_CHUNKSIZE,
    ) -> raveledImage:
        """An intensity image summed over a channel range, flattened for transport.

        Parameters
        ----------
        sample_name : str
            the sample name (the basename shared by an EDAX fileset)
        channel_range : tuple[int, int]
            the (start, stop) energy channel range to sum over
        index0_range : tuple[int, int] | None, optional
            (start, stop) index range along axis 0, by default None, which
            uses the full axis.
        index1_range : tuple[int, int] | None, optional
            (start, stop) index range along axis 1, by default None, which
            uses the full axis.
        chunking_index : int, optional
            the spatial axis (0 or 1) to chunk the summation over, by default 0
        chunksize : int, optional
            number of elements of ``chunking_index`` per chunk, by default 128

        Returns
        -------
        raveledImage
            the flattened image and the shape needed to restore it.
        """
        result = self.get_multi_channel_intensity_image(
            sample_name,
            channel_range,
            index0_range=index0_range,
            index1_range=index1_range,
            chunking_index=chunking_index,
            chunksize=chunksize,
        )
        shp = result.shape
        im = result.ravel().tolist()

        return raveledImage(image=im, shape=shp)

    def get_multi_channel_intensity_image(
        self,
        sample_name: str,
        channel_range: tuple[int, int],
        index0_range: tuple[int, int] | None = None,
        index1_range: tuple[int, int] | None = None,
        chunking_index: int = 0,
        chunksize: int = _DEFAULT_CHUNKSIZE,
    ) -> npt.NDArray[np.int64]:
        """Sum a sample's data cube over a range of energy channels.

        The summation is chunked along one spatial axis so that the full cube
        is never held in memory at once.

        Parameters
        ----------
        sample_name : str
            the sample name (the basename shared by an EDAX fileset)
        channel_range : tuple[int, int]
            the (start, stop) energy channel range to sum over
        index0_range : tuple[int, int] | None, optional
            (start, stop) index range along axis 0, by default None, which
            uses the full axis.
        index1_range : tuple[int, int] | None, optional
            (start, stop) index range along axis 1, by default None, which
            uses the full axis.
        chunking_index : int, optional
            the spatial axis (0 or 1) to chunk the summation over, by default 0
        chunksize : int, optional
            number of elements of ``chunking_index`` per chunk, by default 128

        Returns
        -------
        npt.NDArray[np.int64]
            the summed intensity image, of shape (n_index0, n_index1).

        Raises
        ------
        ValueError
            If the loaded dataset carries no data array.
        """

        edax_ds = self._load(sample_name)
        data = self._cube(sample_name, edax_ds)
        valid_index_ranges, _ = self._index_ranges(
            edax_ds, [index0_range, index1_range]
        )
        index_ranges = [valid_index_ranges[0], valid_index_ranges[1], channel_range]

        shapes_by_dim = [indx[1] - indx[0] for indx in index_ranges]
        final_shape: tuple[int, int] = (shapes_by_dim[0], shapes_by_dim[1])

        entry_args = {"channel_range": [int(channel_range[0]), int(channel_range[1])]}
        fileset = self._derived_fileset(sample_name, edax_ds, valid_index_ranges)
        if fileset is not None:
            assert self._derived_data is not None
            stored = self._derived_data.lookup(
                fileset, OP_IMAGE, entry_args, final_shape
            )
            if stored is not None:
                return stored

        im_output = np.zeros(final_shape, dtype=np.int64)
        assert im_output.ndim == 2

        acc_dtype = accumulator_dtype(data.dtype, shapes_by_dim[2])

        # prepare channel slice once
        channel_slice = slice(channel_range[0], channel_range[1])

        for chunk in chunk_bounds(*index_ranges[chunking_index], chunksize):
            slices = [
                slice(*index_ranges[0]),
                slice(*index_ranges[1]),
                channel_slice,
            ]
            slices[chunking_index] = slice(*chunk)
            out_slices = tuple(
                slice(
                    slices[idim].start - index_ranges[idim][0],
                    slices[idim].stop - index_ranges[idim][0],
                )
                for idim in range(2)
            )
            # sum directly from the memmap along the channel axis, into an
            # accumulator narrow enough to stay on numpy's fast reduce loop.
            im_output[out_slices] += np.sum(
                data[tuple(slices)], axis=-1, dtype=acc_dtype
            )

        if fileset is not None:
            assert self._derived_data is not None
            self._derived_data.store(fileset, OP_IMAGE, entry_args, im_output)
        return im_output

    def get_spectrum(
        self,
        sample_name: str,
        channel_range: tuple[int, int] | None = None,
        index0_range: tuple[int, int] | None = None,
        index1_range: tuple[int, int] | None = None,
        chunking_index: int = 0,
        chunksize: int = _DEFAULT_CHUNKSIZE,
        spectrum_only: bool = False,
        polygon: Sequence[Vertex] | None = None,
        use_pyramid: bool = True,
        blocks_only: bool = False,
    ) -> Spectrum1d:
        """Sum a sample's data cube over a spatial region into a 1D spectrum.

        The region is a box given by index ranges, or the inside of a polygon.
        With a pyramid of the sample in the derived data store the region is
        assembled from block sums plus the raw pixels along its boundary;
        otherwise the summation is chunked along one spatial axis so that the
        full cube is never held in memory at once.

        Parameters
        ----------
        sample_name : str
            the sample name (the basename shared by an EDAX fileset)
        channel_range : tuple[int, int] | None, optional
            the (start, stop) energy channel range to return, by default None,
            which uses every channel.
        index0_range : tuple[int, int] | None, optional
            (start, stop) index range along axis 0 to sum over, by default
            None, which uses the full axis.
        index1_range : tuple[int, int] | None, optional
            (start, stop) index range along axis 1 to sum over, by default
            None, which uses the full axis.
        chunking_index : int, optional
            the spatial axis (0 or 1) to chunk the summation over, by default 0
        chunksize : int, optional
            number of elements of ``chunking_index`` per chunk, by default 128
        spectrum_only : bool, optional
            read the sample's ``.spc`` file on its own instead of summing the
            map, by default False. There is nothing spatial to sum over then,
            so the index ranges are ignored.
        polygon : Sequence[tuple[float, float]] | None, optional
            the corners of a polygon as ``(index0, index1)`` pairs in pixel
            index units, by default None. When given, the pixels whose
            centres fall inside it are summed instead of a box, and the index
            ranges are replaced by the polygon's bounding box.
        use_pyramid : bool, optional
            answer from the sample's pyramid when the store holds one and
            the handler has pyramids on, by default True. False always sums
            the cube, for comparison.
        blocks_only : bool, optional
            sum only the pyramid blocks lying wholly inside the region and
            leave out the boundary pixels, by default False. The cube is
            not touched; the result is approximate (see
            ``SpectralPyramid.region_spectrum``). Needs a pyramid.

        Returns
        -------
        Spectrum1d
            counts per energy channel over the selected region, carrying the
            channel indices, the physical energy range they span and the
            dataset metadata.
        """

        if spectrum_only:
            return self._get_spc_spectrum(sample_name, channel_range=channel_range)

        mask: npt.NDArray[np.bool_] | None = None
        if polygon is not None:
            edax_ds = self._load(sample_name)
            image_shape = (
                edax_ds.axes_by_index[0].size,
                edax_ds.axes_by_index[1].size,
            )
            mask, index0_range, index1_range = polygon_mask(polygon, image_shape)

        input_index_ranges = [index0_range, index1_range, channel_range]
        valid_index_ranges, physical_ranges, md, md_orig = self._validate_index_ranges(
            sample_name, input_index_ranges
        )
        index_ranges = [
            valid_index_ranges[0],
            valid_index_ranges[1],
            valid_index_ranges[2],
        ]

        edax_ds = self._load(sample_name)
        data = self._cube(sample_name, edax_ds)

        final_shape = (index_ranges[2][1] - index_ranges[2][0],)
        energy_channel_axis = np.arange(index_ranges[2][0], index_ranges[2][1])
        energy_min, energy_max = physical_ranges[2]

        fileset = None
        entry_args = {
            "channel_range": (
                None if channel_range is None else [int(v) for v in channel_range]
            )
        }
        if mask is None:
            fileset = self._derived_fileset(
                sample_name, edax_ds, [index_ranges[0], index_ranges[1]]
            )
        if fileset is not None:
            assert self._derived_data is not None
            stored = self._derived_data.lookup(
                fileset, OP_SPECTRUM, entry_args, final_shape
            )
            if stored is not None:
                return Spectrum1d(
                    energy=energy_channel_axis,
                    intensity=stored,
                    energy_min=energy_min,
                    energy_max=energy_max,
                    metadata=md,
                    original_metadata=md_orig,
                )

        region = "polygon in" if mask is not None else "box"
        extent = (
            f"{region} [{index_ranges[0][0]}:{index_ranges[0][1]}, "
            f"{index_ranges[1][0]}:{index_ranges[1][1]}], channels "
            f"[{index_ranges[2][0]}:{index_ranges[2][1]}]"
        )
        pyramid = self._pyramid(sample_name) if use_pyramid else None
        if blocks_only and pyramid is None:
            msg = f"blocks_only needs a pyramid, and {sample_name} has none in use"
            raise ValueError(msg)
        if pyramid is not None:
            im_output, stats = pyramid.region_spectrum(
                data,
                mask,
                index_ranges[0],
                index_ranges[1],
                index_ranges[2],
                blocks_only=blocks_only,
            )
            spectraLogger.debug(
                "%s: %s from the pyramid: %s", sample_name, extent, stats.summary()
            )
        else:
            spectraLogger.debug(
                "%s: %s summed off the cube%s",
                sample_name,
                extent,
                "" if use_pyramid and self._use_pyramids else " (pyramids off)",
            )
            im_output = self._sum_region(
                data, mask, index_ranges, chunking_index, chunksize
            )
        assert im_output.shape == final_shape

        # an approximate sum is never stored as the full-extent spectrum
        if fileset is not None and not blocks_only:
            assert self._derived_data is not None
            self._derived_data.store(fileset, OP_SPECTRUM, entry_args, im_output)

        return Spectrum1d(
            energy=energy_channel_axis,
            intensity=im_output,
            energy_min=energy_min,
            energy_max=energy_max,
            metadata=md,
            original_metadata=md_orig,
        )

    @staticmethod
    def _sum_region(
        data: npt.NDArray[np.int64],
        mask: npt.NDArray[np.bool_] | None,
        index_ranges: list[tuple[int, int]],
        chunking_index: int,
        chunksize: int,
    ) -> npt.NDArray[np.int64]:
        """The spectrum of a box of the cube, or of the pixels ``mask`` flags
        within it, summed a chunk of one spatial axis at a time."""
        im_output = np.zeros(index_ranges[2][1] - index_ranges[2][0], dtype=np.int64)

        shapes_by_dim = [indx[1] - indx[0] for indx in index_ranges]
        # every chunk sums over both spatial axes, so the number of terms per
        # accumulator element is the chunk length times the un-chunked axis.
        across = shapes_by_dim[1 - chunking_index]
        fast_limit = fast_accumulator_limit(data.dtype) // max(across, 1)
        max_chunk = min(chunksize, fast_limit) if fast_limit >= 1 else chunksize

        chunks = chunk_bounds(*index_ranges[chunking_index], max_chunk)
        longest = max((c[1] - c[0] for c in chunks), default=0)
        acc_dtype = accumulator_dtype(data.dtype, longest * across)

        for chunk in chunks:
            slices = [slice(*rng) for rng in index_ranges]
            slices[chunking_index] = slice(*chunk)
            block = data[tuple(slices)]
            if mask is not None:
                # the mask covers the bounding box the index ranges span
                mask_slices = [slice(None), slice(None)]
                offset = index_ranges[chunking_index][0]
                mask_slices[chunking_index] = slice(
                    chunk[0] - offset, chunk[1] - offset
                )
                partial = np.sum(
                    block[mask[tuple(mask_slices)]], axis=0, dtype=acc_dtype
                )
            else:
                partial = np.sum(block, axis=(0, 1), dtype=acc_dtype)
            assert partial.size == im_output.size
            im_output += partial
        return im_output

    def get_spectrum_and_images(
        self,
        sample_name: str,
        channel_ranges: Sequence[tuple[int, int]],
        include_spectrum: bool = True,
        chunking_index: int = 0,
        chunksize: int = _DEFAULT_CHUNKSIZE,
    ) -> tuple[Spectrum1d | None, list[npt.NDArray[np.int64]]]:
        """The full-extent spectrum and the summed image of every channel
        range, from a single pass over the cube.

        :meth:`get_spectrum` and :meth:`get_multi_channel_intensity_image`
        each read the whole cube: the channel axis is the contiguous one in
        the ``.spd`` layout, so even a narrow channel window touches nearly
        every page of it. Reducing each chunk every way at once costs one
        pass instead of one per result, which is what the precompute script
        wants. Nothing is read from the derived data store here, since the
        caller decides what is missing, but every result is written to it
        when there is one. This is not dispatched by any endpoint.

        Parameters
        ----------
        sample_name : str
            the sample name (the basename shared by an EDAX fileset)
        channel_ranges : Sequence[tuple[int, int]]
            the (start, stop) energy channel ranges to image, each within
            the channel axis
        include_spectrum : bool, optional
            also sum the whole cube into a spectrum, by default True
        chunking_index : int, optional
            the spatial axis (0 or 1) to chunk the pass over, by default 0
        chunksize : int, optional
            number of elements of ``chunking_index`` per chunk, by default 128

        Returns
        -------
        tuple[Spectrum1d | None, list[npt.NDArray[np.int64]]]
            the spectrum (None when not asked for) and one summed image per
            channel range, in the order given.

        Raises
        ------
        IndexRangeError
            If a channel range does not lie within the channel axis.
        ValueError
            If the loaded dataset carries no data array.
        """
        edax_ds = self._load(sample_name)
        data = self._cube(sample_name, edax_ds)
        n_channels = edax_ds.axes_by_index[2].size
        windows = [validate_index_range(rng, n_channels, 2) for rng in channel_ranges]
        index_ranges, physical_ranges = self._index_ranges(edax_ds, [None, None, None])

        shapes_by_dim = [stop - start for start, stop in index_ranges]
        image_shape = (shapes_by_dim[0], shapes_by_dim[1])
        images = [np.zeros(image_shape, dtype=np.int64) for _ in windows]
        spectrum: npt.NDArray[np.int64] | None = None
        if include_spectrum:
            spectrum = np.zeros(shapes_by_dim[2], dtype=np.int64)

        # the spectrum sums every pixel of a chunk into one accumulator
        # element, so it is what bounds the chunk length (as in get_spectrum)
        across = shapes_by_dim[1 - chunking_index]
        fast_limit = fast_accumulator_limit(data.dtype) // max(across, 1)
        max_chunk = min(chunksize, fast_limit) if fast_limit >= 1 else chunksize
        chunks = chunk_bounds(*index_ranges[chunking_index], max_chunk)
        longest = max((c[1] - c[0] for c in chunks), default=0)
        spectrum_dtype = accumulator_dtype(data.dtype, longest * across)
        image_dtypes = [
            accumulator_dtype(data.dtype, stop - start) for start, stop in windows
        ]

        for chunk in chunks:
            slices = [slice(*rng) for rng in index_ranges]
            slices[chunking_index] = slice(*chunk)
            # a view of the memmap: the first reduction faults the chunk in
            # and the rest come out of the page cache
            block = data[tuple(slices)]
            if spectrum is not None:
                spectrum += np.sum(block, axis=(0, 1), dtype=spectrum_dtype)
            out_slices: list[slice] = [slice(None), slice(None)]
            out_slices[chunking_index] = slice(*chunk)
            for image, (start, stop), dtype in zip(
                images, windows, image_dtypes, strict=True
            ):
                image[tuple(out_slices)] += np.sum(
                    block[:, :, start:stop], axis=-1, dtype=dtype
                )

        fileset = self._derived_fileset(
            sample_name, edax_ds, [index_ranges[0], index_ranges[1]]
        )
        if fileset is not None:
            assert self._derived_data is not None
            if spectrum is not None:
                self._derived_data.store(
                    fileset, OP_SPECTRUM, {"channel_range": None}, spectrum
                )
            for image, (start, stop) in zip(images, windows, strict=True):
                self._derived_data.store(
                    fileset, OP_IMAGE, {"channel_range": [start, stop]}, image
                )

        result: Spectrum1d | None = None
        if spectrum is not None:
            energy_min, energy_max = physical_ranges[2]
            result = Spectrum1d(
                energy=np.arange(*index_ranges[2]),
                intensity=spectrum,
                energy_min=energy_min,
                energy_max=energy_max,
                metadata=_make_serializeable_dict(edax_ds.metadata),
                original_metadata=_make_serializeable_dict(edax_ds.original_metadata),
            )
        return result, images

    def _get_spc_spectrum(
        self,
        sample_name: str,
        channel_range: tuple[int, int] | None = None,
    ) -> Spectrum1d:
        """The spectrum stored in a sample's ``.spc`` file.

        Parameters
        ----------
        sample_name : str
            the sample name (the basename of the ``.spc``)
        channel_range : tuple[int, int] | None, optional
            the (start, stop) energy channel range to return, by default None,
            which uses every channel.

        Returns
        -------
        Spectrum1d
            the counts per energy channel as stored in the file, carrying the
            channel indices, the physical energy range they span and the
            file's metadata.

        Raises
        ------
        ValueError
            If the loaded dataset carries no data array, or is not 1D.
        """
        edax_ds = self._load(sample_name, spectrum_only=True)
        data = self._cube(sample_name, edax_ds)
        if data.ndim != 1:
            msg = f"expected a 1D spectrum for {sample_name}, got shape {data.shape}"
            raise ValueError(msg)

        (valid_range,), (physical_range,) = self._index_ranges(edax_ds, [channel_range])
        intensity = np.asarray(data[valid_range[0] : valid_range[1]], dtype=np.int64)

        return Spectrum1d(
            energy=np.arange(valid_range[0], valid_range[1]),
            intensity=intensity,
            energy_min=physical_range[0],
            energy_max=physical_range[1],
            metadata=_make_serializeable_dict(edax_ds.metadata),
            original_metadata=_make_serializeable_dict(edax_ds.original_metadata),
        )

    def get_axis_sizes(
        self, sample_name: str, spectrum_only: bool = False
    ) -> tuple[int, ...]:
        """The size of each axis of a sample, in array order, read from the
        header without loading the data."""
        ds = self._load(sample_name, metadata_only=True, spectrum_only=spectrum_only)
        return tuple(ds.axes_by_index[i].size for i in sorted(ds.axes_by_index))

    def get_refined_metadata(
        self, sample_name: str, spectrum_only: bool = False
    ) -> MetadataModel:
        """The structured metadata of a sample, read without loading its data.

        Parameters
        ----------
        sample_name : str
            the sample name (the basename shared by an EDAX fileset)
        spectrum_only : bool, optional
            read the sample's ``.spc`` on its own rather than the map, by
            default False

        Returns
        -------
        MetadataModel
            the subset of the EDAX metadata the API exposes.
        """
        return self._load(
            sample_name, metadata_only=True, spectrum_only=spectrum_only
        ).refined_metadata

    def get_combined_metadata(
        self, sample_name: str, spectrum_only: bool = False
    ) -> CombinedMetadata:
        """The metadata, axes and data shape of a sample.

        Unlike :meth:`get_refined_metadata` this opens the ``.spd`` payload,
        since the data shape comes from the array itself.

        Parameters
        ----------
        sample_name : str
            the sample name (the basename shared by an EDAX fileset)
        spectrum_only : bool, optional
            describe the sample's ``.spc`` on its own rather than the map, by
            default False

        Returns
        -------
        CombinedMetadata
            the refined metadata, the axes keyed by their position in the
            array and the shape of the data: (index0, index1, channel) for a
            map, (channel,) for a standalone spectrum.

        Raises
        ------
        ValueError
            If the loaded dataset carries no data array.
        """
        fl = self._load(sample_name, spectrum_only=spectrum_only)
        mm = fl.refined_metadata

        axes = fl.axes_by_index
        shp = self._cube(sample_name, fl).shape
        assert len(shp) == (1 if spectrum_only else 3)

        return CombinedMetadata(metadata=mm, axes_by_index=axes, data_shape=shp)
