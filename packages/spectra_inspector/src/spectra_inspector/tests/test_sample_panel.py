"""The data selection page's sample panel."""

import importlib

import dash
import pytest
import requests
from dash import no_update

from spectra_inspector.components.dataset_selector import list_store_data
from spectra_inspector.components.sample_panel import image_options
from spectra_inspector.settings import ENV_PREFIX
from spectra_inspector.utilities.interface import SpectraInspectorServerInterface
from spectra_inspector.utilities.model import (
    AvailableDatasets,
    sampleImage,
    sampleImages,
    sampleMetadata,
)

LISTING = list_store_data(
    AvailableDatasets(
        available_files=["C-29 Map 1", "C-29 Map 2", "C-12"],
        available_spectra=["S-1"],
        sample_metadata=sampleMetadata(
            map_samples={
                "C-29 Map 1": "C-29",
                "C-29 Map 2": "C-29",
                "C-12": "C-12",
                "S-1": "S-1",
            }
        ),
    )
)


def _image(path: str) -> sampleImage:
    return sampleImage(
        path=path, name=path.rsplit("/", maxsplit=1)[-1], width=400, height=200
    )


@pytest.fixture
def page(monkeypatch):
    monkeypatch.setenv(f"{ENV_PREFIX}DESKTOP_MODE", "false")
    from spectra_inspector.main import app  # noqa: F401

    return importlib.import_module(dash.page_registry["pages.data_selection"]["module"])


def _serve(mocker, page, **attrs):
    interface = mocker.patch.object(page, "SpectraInspectorServerInterface")
    interface.return_value.configure_mock(**attrs)
    return interface.return_value


def _found(*paths: str) -> dict:
    return {
        "return_value": sampleImages(
            sample_id="C-29", images=[_image(p) for p in paths]
        )
    }


def _update(page, selected, shown=None):
    return page.update_sample_panel(selected, LISTING, {}, shown)


def test_nothing_selected_hides_the_panel(page):
    store, hidden, *_ = _update(page, None)
    assert store is None
    assert hidden is True


def test_several_images_get_a_switcher(page, mocker):
    sisi = _serve(mocker, page)
    sisi.get_sample_images.configure_mock(**_found("C-29/slab.jpg", "C-29/BSE.png"))
    store, hidden, images_hidden, switcher_hidden, options, value, maps = _update(
        page, "C-29 Map 1"
    )
    sisi.get_sample_images.assert_called_once_with("C-29", directory_sync=mocker.ANY)
    assert store["sample"] == "C-29"
    assert (hidden, images_hidden, switcher_hidden) == (False, False, False)
    assert [o["label"] for o in options] == ["slab", "BSE"]
    assert value == "C-29/slab.jpg"
    assert maps == []


def test_one_image_needs_no_switcher(page, mocker):
    sisi = _serve(mocker, page)
    sisi.get_sample_images.configure_mock(**_found("C-29/slab.jpg"))
    assert _update(page, "C-29 Map 1")[3] is True


def test_another_dataset_of_the_sample_shown_changes_nothing(page, mocker):
    sisi = _serve(mocker, page)
    sisi.get_sample_images.configure_mock(**_found("C-29/slab.jpg"))
    store = _update(page, "C-29 Map 1")[0]
    assert _update(page, "C-29 Map 2", store) == (no_update,) * 7
    sisi.get_sample_images.assert_called_once()


def test_a_sample_without_images_lists_its_maps(page, mocker):
    sisi = _serve(mocker, page)
    sisi.get_sample_images.configure_mock(**_found())
    _, hidden, images_hidden, _, _, value, maps = _update(page, "C-29 Map 2")
    assert (hidden, images_hidden, value) == (False, True, None)
    assert [li.children for li in maps[1].children] == ["C-29 Map 1", "C-29 Map 2"]


def test_a_spectrum_only_sample_has_no_maps_to_list(page, mocker):
    sisi = _serve(mocker, page)
    sisi.get_sample_images.configure_mock(**_found())
    (message,) = _update(page, "S-1")[6]
    assert message.children == "No maps of sample S-1."


def test_a_failed_request_lists_the_maps_and_is_not_remembered(page, mocker):
    sisi = _serve(mocker, page)
    sisi.get_sample_images.side_effect = requests.exceptions.ConnectionError()
    store, _, images_hidden, _, _, _, maps = _update(page, "C-29 Map 1")
    assert store is None
    assert images_hidden is True
    assert "Could not list images" in maps[0].children
    assert len(maps[2].children) == 2


def test_show_sample_image(page, mocker):
    sisi = _serve(mocker, page)
    sisi.get_sample_image.return_value = "data:image/jpeg;base64,abc"
    shown = {"sample": "C-29", "images": [_image("C-29/slab.jpg").model_dump()]}
    assert page.show_sample_image(shown, "C-29/slab.jpg", {}) == (
        "data:image/jpeg;base64,abc",
        "slab.jpg · 400 x 200 px",
        "slab.jpg",
    )
    assert page.show_sample_image(shown, "C-12/gone.jpg", {}) == (None, "", "")
    assert page.show_sample_image(None, None, {}) == (None, "", "")

    sisi.get_sample_image.side_effect = requests.exceptions.ConnectionError()
    src, caption, _ = page.show_sample_image(shown, "C-29/slab.jpg", {})
    assert src is None
    assert "Could not load slab.jpg" in caption


def test_images_of_the_same_name_are_told_apart_by_path():
    images = [_image(p).model_dump() for p in ("a/slab.jpg", "b/slab.jpg", "b/cl.png")]
    assert [o["label"] for o in image_options(images)] == [
        "a/slab.jpg",
        "b/slab.jpg",
        "cl",
    ]


def test_interface_returns_the_image_as_a_data_uri(mocker):
    get = mocker.patch.object(SpectraInspectorServerInterface, "_get")
    get.return_value.status_code = 200
    get.return_value.content = b"abc"
    get.return_value.headers = {"Content-Type": "image/png"}
    sisi = SpectraInspectorServerInterface()
    assert sisi.get_sample_image("C-29", "a.png") == "data:image/png;base64,YWJj"
    assert get.call_args.kwargs["params"] == {"sample_id": "C-29", "path": "a.png"}
