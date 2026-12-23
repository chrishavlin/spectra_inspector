"""The data selection page's callbacks: the table's rows and selection, the
map link and the round trip to the inspector."""

import importlib
import json

import dash
import pytest
from dash import no_update
from dash._callback_context import context_value
from dash._utils import AttributeDict

from spectra_inspector.components.dataset_selector import list_store_data
from spectra_inspector.components.dataset_table import (
    NO_SAMPLE,
    listing_sample_ids,
    sample_map_list,
    sample_rows,
    sample_state,
)
from spectra_inspector.settings import ENV_PREFIX
from spectra_inspector.utilities.model import (
    AvailableDatasets,
    sampleMetadata,
    sampleMetadataCSVrecord,
)


def _record(sample_id: str, lat: float | None, lon: float | None, sample_type: str):
    return sampleMetadataCSVrecord(
        sample_id=sample_id,
        lat=lat,
        lon=lon,
        elevation=1100.0,
        group_name="Transect",
        sample_type=sample_type,
        description="a rock",
    )


AVAILABLE = AvailableDatasets(
    available_files=["C-12", "C-29 Map 1", "C-29 Map 2"],
    available_spectra=["C-12", "S-1"],
    sample_metadata=sampleMetadata(
        records=[
            _record("C-12", -50.9, -72.9, "Gabbro"),
            _record("C-29", -51.0, -73.0, "Diorite"),
        ],
        map_samples={"C-12": "C-12", "C-29 Map 1": "C-29", "C-29 Map 2": "C-29"},
    ),
)
LISTING = list_store_data(AVAILABLE)


@pytest.fixture
def page(monkeypatch):
    monkeypatch.setenv(f"{ENV_PREFIX}DESKTOP_MODE", "false")
    from spectra_inspector.main import app  # noqa: F401

    # the module as dash registered it: importing it by its package path would
    # register every callback a second time
    return importlib.import_module(dash.page_registry["pages.data_selection"]["module"])


@pytest.fixture(autouse=True)
def _clear_context():
    yield
    context_value.set(AttributeDict(triggered_inputs=[]))


def _trigger(*triggers: tuple[dict | str, str]) -> None:
    def prop_id(component_id, prop):
        if isinstance(component_id, dict):
            component_id = json.dumps(
                component_id, sort_keys=True, separators=(",", ":")
            )
        return f"{component_id}.{prop}"

    context_value.set(
        AttributeDict(
            triggered_inputs=[{"prop_id": prop_id(*t)} for t in triggers],
            updated_props={},
        )
    )


def _names(rows: list[dict]) -> list[str]:
    return [row["name"] for row in rows]


def test_inspector_href(page):
    assert page.inspector_href("C-12", spectrum_only=False) == "/inspector/C-12"
    assert (
        page.inspector_href("C-12", spectrum_only=True)
        == "/inspector/C-12?spectrum_only=true"
    )
    assert page.inspector_href("C-29 Map 1", False) == "/inspector/C-29%20Map%201"
    assert page.inspector_href(None, spectrum_only=False) == "/inspector/none"


def test_active_dataset_display(page):
    (empty,) = page.active_dataset_display(None, spectrum_only=False)
    assert "No dataset" in empty.children

    _, badge, link = page.active_dataset_display("C-12", spectrum_only=True)
    assert badge.children == "C-12"
    assert link.href == "/inspector/C-12?spectrum_only=true"


def test_metadata_footer(page):
    assert page.metadata_footer(None, spectrum_only=False) == []

    (link,) = page.metadata_footer("C-12", spectrum_only=True)
    assert link.href == "/inspector/C-12?spectrum_only=true"


def test_sample_summary(page):
    summary = page.sample_summary("C-29 Map 1", LISTING["sample_metadata"])
    line, description = summary.children
    assert line.children == (
        "C-29 Map 1 · sample C-29 · group Transect · Diorite · "
        "-51.00000, -73.00000 · 1100 m"
    )
    assert description.children == "a rock"


def test_sample_summary_without_a_record(page):
    summary = page.sample_summary("X-1", LISTING["sample_metadata"])
    (line,) = summary.children
    assert line.children == "X-1"
    assert page.sample_summary("X-1", None).children[0].children == "X-1"


@pytest.mark.parametrize(
    ("selected_rows", "expected"),
    [
        (None, None),
        ([], None),
        ([{"name": "C-12"}], "C-12"),
        ({"ids": ["C-12"]}, "C-12"),
        ({"ids": []}, None),
    ],
)
def test_selected_row_name(page, selected_rows, expected):
    assert page.selected_row_name(selected_rows) == expected


def test_a_row_picked_in_the_grid_becomes_the_selection(page):
    _trigger((page._GRID_ID, "selectedRows"))
    assert page.sync_table_selection([{"name": "C-12"}], None) == ("C-12", no_update)
    assert page.sync_table_selection([{"name": "C-12"}], "C-12") == (
        no_update,
        no_update,
    )


def test_a_grid_selection_emptied_by_a_filter_keeps_the_dataset(page):
    _trigger((page._GRID_ID, "selectedRows"))
    assert page.sync_table_selection([], "C-12") == (no_update, no_update)


def test_the_grid_follows_the_dropdown(page):
    _trigger((page._DROPDOWN_ID, "value"))
    assert page.sync_table_selection([], "C-12") == (no_update, {"ids": ["C-12"]})
    assert page.sync_table_selection([{"name": "C-12"}], None) == (no_update, [])
    assert page.sync_table_selection([{"name": "C-12"}], "none") == (no_update, [])
    assert page.sync_table_selection({"ids": ["C-12"]}, "C-12") == (
        no_update,
        no_update,
    )
    assert page.sync_table_selection(None, None) == (no_update, no_update)


def test_table_rows_follow_the_mode_and_filters(page):
    _trigger((page._LISTSTORE_ID, "data"))
    rows, selected, groups, types = page.update_table_rows(
        LISTING, False, None, None, False, [], "C-12"
    )
    assert _names(rows) == ["C-12", "C-29 Map 1", "C-29 Map 2"]
    # a new listing clears the selection elsewhere: nothing is re-selected
    assert selected is no_update
    assert groups == ["Transect"]
    assert types == ["Diorite", "Gabbro"]

    rows, *_ = page.update_table_rows(LISTING, True, None, None, False, [], None)
    assert _names(rows) == ["C-12", "S-1"]


def test_a_filter_change_reselects_the_dataset_when_its_row_is_back(page):
    _trigger((page.tableIDs.types.indexed, "value"))
    rows, selected, *_ = page.update_table_rows(
        LISTING, False, None, ["Gabbro"], False, [], "C-29 Map 1"
    )
    assert _names(rows) == ["C-12"]
    assert selected is no_update

    rows, selected, *_ = page.update_table_rows(
        LISTING, False, None, [], False, [], "C-29 Map 1"
    )
    assert selected == {"ids": ["C-29 Map 1"]}


def test_the_map_selection_filters_the_rows(page):
    _trigger((page._SAMPLEFILTER_ID, "data"))
    rows, *_ = page.update_table_rows(LISTING, False, None, None, False, ["C-29"], None)
    assert _names(rows) == ["C-29 Map 1", "C-29 Map 2"]


def test_clear_shows_for_a_map_filter_or_an_active_dataset(page):
    assert page.update_clear_display([], None) == (True, "")
    assert page.update_clear_display([], "none") == (True, "")
    assert page.update_clear_display(["C-29"], None) == (False, "Map selection: C-29")
    assert page.update_clear_display([], "C-12") == (False, "")


def test_table_count(page):
    rows = [{"name": "C-12"}]
    assert page.update_table_count(None, LISTING, False) == "3 datasets"
    assert page.update_table_count(rows, LISTING, False) == "1 of 3 datasets"
    assert page.update_table_count(rows, LISTING, True) == "1 of 2 spectra"
    truncated = {**LISTING, "truncated": True}
    assert "dataset limit" in page.update_table_count(None, truncated, False)


def test_hydrate_selection(page):
    store = {"selected_dataset": "C-29 Map 1"}
    options, value, _ = page.hydrate_selection({}, LISTING, store)
    assert value == "C-29 Map 1"
    assert [o["value"] for o in options] == ["none", *AVAILABLE.available_files]


def test_hydrate_selection_in_spectrum_mode_sends_the_spectrum_list(page):
    store = {"selected_dataset": "S-1", "spectrum_only": True}
    options, value, _ = page.hydrate_selection({}, LISTING, store)
    assert value == "S-1"
    assert [o["value"] for o in options] == ["none", "C-12", "S-1"]


@pytest.mark.parametrize(
    "store",
    [None, {}, {"selected_dataset": "none"}, {"selected_dataset": "not listed"}],
)
def test_hydrate_selection_without_a_listed_selection(page, store):
    assert page.hydrate_selection({}, LISTING, store) == (no_update,) * 3


def _mock_interface(mocker, page, **attrs):
    sisi = mocker.MagicMock()
    for key, value in attrs.items():
        setattr(sisi, key, value)
    mocker.patch.object(
        page, "SpectraInspectorServerInterface", mocker.MagicMock(return_value=sisi)
    )
    return sisi


def test_refresh_listing(page, mocker):
    sisi = _mock_interface(
        mocker, page, get_available_datasets=mocker.MagicMock(return_value=AVAILABLE)
    )
    store = {"selected_dataset": "C-12", "metadata_json": "{}"}

    listing, options, value, new_store = page.refresh_listing(1, store, False)

    sisi.get_available_datasets.assert_called_once_with(
        refresh_db=True, directory_sync={}
    )
    assert listing == LISTING
    assert [o["value"] for o in options] == ["none", *AVAILABLE.available_files]
    assert value is None
    assert new_store["selected_dataset"] == "none"
    assert new_store["sample_metadata"] == LISTING["sample_metadata"]


def test_refresh_listing_without_a_click(page, mocker):
    sisi = _mock_interface(mocker, page)
    assert page.refresh_listing(0, {}, False) == (no_update,) * 4
    sisi.get_available_datasets.assert_not_called()


def test_update_selected_dataset_clears_the_selection(page, mocker):
    sisi = _mock_interface(mocker, page)
    active, metadata, footer, store = page.update_selected_dataset(
        None, None, {}, LISTING, False
    )

    sisi.get_combined_image_metadata.assert_not_called()
    assert "No dataset" in active[0].children
    assert "Select a sample or a dataset" in metadata.children
    assert footer == []
    assert store["selected_dataset"] is None
    assert store["sample_metadata"] == LISTING["sample_metadata"]


def test_map_click_on_a_sample_with_one_dataset_selects_it(page):
    _trigger((page._MAP_ID, "clickData"))
    click = {"points": [{"curveNumber": 1, "customdata": ["x", "C-12"]}]}
    assert page.filter_table_from_map(None, click, 0, LISTING, [], False, None) == (
        ["C-12"],
        "C-12",
        {"sample": "C-12", "at": "C-12", "n": 1},
        sample_state("C-12"),
    )


def test_map_click_on_a_sample_with_several_datasets_only_filters(page):
    _trigger((page._MAP_ID, "clickData"))
    click = {"points": [{"curveNumber": 1, "customdata": ["x", "C-29"]}]}
    assert page.filter_table_from_map(None, click, 0, LISTING, [], False, None) == (
        ["C-29"],
        no_update,
        {"sample": "C-29", "at": None, "n": 1},
        sample_state("C-29"),
    )


@pytest.mark.parametrize(
    ("current", "expected"),
    [("C-12", None), ("C-29 Map 1", no_update)],
)
def test_map_click_on_a_sample_with_several_datasets_clears_another_selection(
    page, current, expected
):
    _trigger((page._MAP_ID, "clickData"))
    click = {"points": [{"curveNumber": 1, "customdata": ["x", "C-29"]}]}
    result = page.filter_table_from_map(None, click, 0, LISTING, [], False, current)
    assert result[:2] == (["C-29"], expected)


def test_map_click_on_stacked_samples_filters_to_all_of_them(page):
    stacked = AvailableDatasets(
        available_files=["C-12", "C-13"],
        sample_metadata=sampleMetadata(
            records=[
                _record("C-12", -50.9, -72.9, "Gabbro"),
                _record("C-13", -50.9, -72.9, "Gabbro"),
            ],
            map_samples={"C-12": "C-12", "C-13": "C-13"},
        ),
    )
    _trigger((page._MAP_ID, "clickData"))
    click = {"points": [{"curveNumber": 1, "customdata": ["x", "C-13"]}]}
    # one dataset each, but which was meant is not known: nothing is selected
    assert page.filter_table_from_map(
        None, click, 0, list_store_data(stacked), [], False, "C-12"
    ) == (
        ["C-13", "C-12"],
        no_update,
        {"sample": "C-13", "at": "C-12", "n": 1},
        sample_state(choices=["C-13", "C-12"]),
    )


def test_map_click_on_an_unknown_point_is_ignored(page):
    _trigger((page._MAP_ID, "clickData"))
    click = {"points": [{"curveNumber": 1, "customdata": ["x", "0"]}]}
    assert page.filter_table_from_map(None, click, 0, LISTING, [], False, None) == (
        (no_update,) * 4
    )


def test_map_click_counts_up_the_focus(page):
    _trigger((page._MAP_ID, "clickData"))
    click = {"points": [{"curveNumber": 1, "customdata": ["x", "C-12"]}]}
    args = (None, click, 0, LISTING, ["C-12"], False, "C-12")
    state = sample_state("C-12")
    # the same sample again: nothing to filter or select, but gone to anew
    assert page.filter_table_from_map(*args, {"sample": "C-12", "n": 4}, state) == (
        no_update,
        no_update,
        {"sample": "C-12", "at": "C-12", "n": 5},
        no_update,
    )


def test_a_dataset_selected_off_the_map_moves_the_map(page):
    # a row of the table: the map goes to its sample, as for a click on it
    focus = page.focus_map_on_selection(
        "C-29 Map 1", None, LISTING, {"extent": True, "n": 2}
    )
    assert focus == {"sample": "C-29", "at": "C-29 Map 1", "n": 3}
    assert page.focus_map_on_selection("C-12", None, LISTING, None) == {
        "sample": "C-12",
        "at": "C-12",
        "n": 1,
    }
    # the selection a click on the map made: the click has moved the map
    assert page.focus_map_on_selection("C-29 Map 1", None, LISTING, focus) is no_update
    # no sample to go to
    assert page.focus_map_on_selection("S-1", None, LISTING, focus) is no_update


@pytest.mark.parametrize("selected", [None, "none"])
def test_deselecting_keeps_the_focus(page, selected):
    focus = {"sample": "C-29", "at": "C-29 Map 1", "n": 3}
    # only the dataset is forgotten, so that selecting it again moves the map
    assert page.focus_map_on_selection(selected, None, LISTING, focus) == {
        "sample": "C-29",
        "at": None,
        "n": 3,
    }
    assert page.focus_map_on_selection(selected, None, LISTING, None) is no_update
    assert (
        page.focus_map_on_selection(selected, None, LISTING, {"sample": "C-29", "n": 3})
        is no_update
    )


def test_map_figure_stays_put_when_the_dataset_is_deselected(page):
    focus = {"sample": "C-29", "at": "C-29 Map 1", "n": 3}
    active = page.update_map_figure(LISTING, "Satellite", None, "C-29 Map 1", [], focus)
    for after in (focus, {**focus, "at": None}):
        fig = page.update_map_figure(LISTING, "Satellite", None, None, [], after)
        assert fig.layout.map.center == active.layout.map.center
        assert fig.layout.map.zoom == active.layout.map.zoom
        assert list(fig.data[0].lat) == []


def test_map_box_selection_filters_and_emptying_it_lifts_the_filter(page):
    _trigger((page._MAP_ID, "selectedData"))
    selected = {
        "points": [
            {"curveNumber": 1, "customdata": ["x", "C-29"]},
            {"curveNumber": 1, "customdata": ["x", "C-12"]},
        ]
    }
    args = (None, 0, LISTING)
    assert page.filter_table_from_map(selected, *args, [], False, None) == (
        ["C-29", "C-12"],
        no_update,
        no_update,
        no_update,
    )
    assert page.filter_table_from_map(selected, *args, ["C-29", "C-12"], False, None)[
        0
    ] is (no_update)
    assert page.filter_table_from_map(None, *args, ["C-29"], False, None) == (
        [],
        no_update,
        no_update,
        no_update,
    )


@pytest.mark.parametrize(
    ("current", "expected"),
    [("C-12", None), ("C-29 Map 1", no_update)],
)
def test_map_box_selection_clears_a_selection_outside_it(page, current, expected):
    _trigger((page._MAP_ID, "selectedData"))
    selected = {"points": [{"curveNumber": 1, "customdata": ["x", "C-29"]}]}
    result = page.filter_table_from_map(selected, None, 0, LISTING, [], False, current)
    assert result == (["C-29"], expected, no_update, no_update)


def test_emptying_the_map_selection_keeps_the_active_dataset(page):
    _trigger((page._MAP_ID, "selectedData"))
    result = page.filter_table_from_map(None, None, 0, LISTING, ["C-29"], False, "C-12")
    assert result == ([], no_update, no_update, no_update)


def test_clear_button_lifts_the_map_filter_and_deselects(page):
    _trigger((page.tableIDs.clearsamples.indexed, "n_clicks"))
    args = (None, None, 1, LISTING)
    focus = {"sample": "C-29", "n": 1}
    # the focus is left alone: the map stays where it is
    assert page.filter_table_from_map(*args, ["C-29"], False, "C-29 Map 1", focus) == (
        [],
        None,
        no_update,
        no_update,
    )
    assert page.filter_table_from_map(*args, [], False, "C-12") == (
        no_update,
        None,
        no_update,
        no_update,
    )
    assert page.filter_table_from_map(*args, [], False, None) == (no_update,) * 4
    # not a press: the button arriving with the page
    assert page.filter_table_from_map(None, None, 0, LISTING, [], False, "C-12") == (
        (no_update,) * 4
    )


def test_a_new_listing_lifts_the_map_filter(page):
    _trigger((page._LISTSTORE_ID, "data"))
    assert page.filter_table_from_map(
        None, None, 0, LISTING, ["C-29"], False, "C-12"
    ) == ([], no_update, no_update, no_update)
    assert page.filter_table_from_map(
        None, None, 0, LISTING, [], False, None, {"sample": "C-29", "n": 2}
    ) == (no_update, no_update, None, no_update)


def test_map_figure_dims_filtered_samples_and_rings_the_active_one(page):
    rows = [{"name": "C-12", "sample_id": "C-12"}]

    fig = page.update_map_figure(LISTING, "Satellite", rows, "C-12", [])
    assert [row[-1] for row in fig.data[1].customdata] == ["C-12", "C-29"]
    assert fig.data[1].selectedpoints == (0,)
    assert list(fig.data[0].lat) == [-50.9]
    assert fig.layout.map.center.lat == -50.9
    assert fig.layout.map.style["sources"]["esri-world-imagery"]["maxzoom"] == 17


def test_map_figure_follows_the_style_and_the_selection(page):
    fig = page.update_map_figure(LISTING, "OpenStreetMap", None, "C-29 Map 1", [])
    assert fig.layout.map.style == "open-street-map"
    assert fig.data[1].selectedpoints is None
    assert fig.layout.map.center.lat == -51.0

    # nothing selected: no ring, and the listing's own center
    fig = page.update_map_figure(LISTING, "OpenStreetMap", None, None, [])
    assert list(fig.data[0].lat) == []
    assert fig.layout.map.center.lat == pytest.approx(-50.95)


def test_map_figure_keeps_the_view_but_not_a_spent_selection_outline(page):
    args = (LISTING, "Satellite", None, None)
    plain = page.update_map_figure(*args, [])
    filtered = page.update_map_figure(*args, ["C-29"])
    # same samples: plotly keeps the user's zoom and pan
    assert plain.layout.uirevision == filtered.layout.uirevision
    # the map filter changed: the outline that set or stood for it goes
    assert plain.layout.selectionrevision != filtered.layout.selectionrevision


def test_map_figure_zooms_to_the_clicked_sample(page, monkeypatch):
    args = (LISTING, "Satellite", None, None, [])
    overview = page.update_map_figure(*args)
    first = page.update_map_figure(*args, {"sample": "C-29", "n": 1})
    again = page.update_map_figure(*args, {"sample": "C-29", "n": 2})

    # no dataset is active: the clicked sample is what the map centers on
    assert first.layout.map.center.lat == pytest.approx(-51.0)
    assert first.layout.map.zoom > overview.layout.map.zoom
    # plotly applies a figure's zoom over the user's only when it changed
    assert again.layout.map.zoom != first.layout.map.zoom
    assert again.layout.map.zoom == pytest.approx(first.layout.map.zoom, abs=1e-3)
    # and so for each coordinate of the center, after a pan
    assert again.layout.map.center.lat != first.layout.map.center.lat
    assert again.layout.map.center.lon != first.layout.map.center.lon
    assert again.layout.map.center.lon == pytest.approx(-73.0)

    # an active dataset is what the map centers on, at the same zoom
    active = page.update_map_figure(
        LISTING, "Satellite", None, "C-12", [], {"sample": "C-29", "n": 1}
    )
    assert active.layout.map.center.lat == pytest.approx(-50.9)
    assert active.layout.map.zoom == first.layout.map.zoom

    monkeypatch.setenv(f"{ENV_PREFIX}MAP_ZOOM_ON_SELECT_PERCENT", "0")
    # the setting leaves the zoom alone: the map only centers on the sample
    off = page.update_map_figure(*args, {"sample": "C-29", "n": 1})
    assert off.layout.map.zoom == overview.layout.map.zoom
    assert off.layout.map.center.lat == pytest.approx(-51.0)


def test_zoom_to_extent_shows_every_sample(page):
    assert page.zoom_to_extent(0, None, None) is no_update
    focus = page.zoom_to_extent(1, {"sample": "C-29", "n": 3}, "C-12")
    assert focus == {"extent": True, "at": "C-12", "n": 4}

    clicked = page.update_map_figure(
        LISTING, "Satellite", None, "C-12", [], {"sample": "C-12", "n": 3}
    )
    fig = page.update_map_figure(LISTING, "Satellite", None, "C-12", [], focus)
    # the middle of the samples although a dataset is active, and further out
    assert fig.layout.map.center.lat == pytest.approx(-50.95)
    assert fig.layout.map.center.lat != -50.95
    assert fig.layout.map.zoom < clicked.layout.map.zoom

    # another dataset becomes active: the map goes to it again
    fig = page.update_map_figure(LISTING, "Satellite", None, "C-29 Map 1", [], focus)
    assert fig.layout.map.center.lat == pytest.approx(-51.0)


def test_map_figure_for_a_listing_without_samples(page):
    fig = page.update_map_figure(list_store_data(None), "Satellite", [], None, [])
    assert len(fig.data[1].lat) == 1


SESSION = {
    "working_directory": "session-a",
    "available_files": AVAILABLE.available_files,
    "available_spectra": AVAILABLE.available_spectra,
    "sample_metadata": LISTING["sample_metadata"],
}


def test_hydrate_selection_reads_the_sessions_listing_before_the_store_has_it(page):
    # desktop mode renders the page empty; the listing store is hydrated by a
    # sibling callback that may not have landed yet
    store = {**SESSION, "selected_dataset": "C-29 Map 1"}
    options, value, _ = page.hydrate_selection({}, list_store_data(None), store)
    assert value == "C-29 Map 1"
    assert [o["value"] for o in options] == ["none", *AVAILABLE.available_files]


def test_update_selected_dataset_keeps_a_sessions_sample_records(page, mocker):
    _mock_interface(mocker, page)
    _, _, _, store = page.update_selected_dataset(
        None, None, dict(SESSION), list_store_data(None), False
    )
    assert store["sample_metadata"] == LISTING["sample_metadata"]


# C-40 has no location, X-1 is not on the sheet
SHEET_GAPS = list_store_data(
    AvailableDatasets(
        available_files=["C-12", "C-40", "X-1"],
        sample_metadata=sampleMetadata(
            records=[
                _record("C-12", -50.9, -72.9, "Gabbro"),
                _record("C-40", None, None, "Gabbro"),
            ],
            map_samples={"C-12": "C-12", "C-40": "C-40", "X-1": "X-1"},
        ),
    )
)


def test_sample_rows_count_the_datasets_of_the_mode():
    maps = sample_rows(LISTING, spectrum_only=False)
    # the spectrum S-1 has no sample in the listing
    assert [(r["sample_id"], r["n_datasets"]) for r in maps] == [
        ("C-12", 1),
        ("C-29", 2),
        (NO_SAMPLE, 0),
    ]
    assert maps[1]["datasets"] == "C-29 Map 1 C-29 Map 2"
    spectra = sample_rows(LISTING, spectrum_only=True)
    assert [r["n_datasets"] for r in spectra] == [1, 0, 1]


def test_samples_without_a_record_or_a_location_get_a_row():
    rows = {r["sample_id"]: r for r in sample_rows(SHEET_GAPS, spectrum_only=False)}
    assert list(rows) == ["C-12", "C-40", "X-1"]
    assert rows["C-40"]["lat"] is None
    assert rows["X-1"]["group_name"] == ""
    assert rows["X-1"]["n_datasets"] == 1


def test_datasets_without_a_sample_sheet_share_a_row():
    listing = list_store_data(AvailableDatasets(available_files=["a", "b"]))
    (row,) = sample_rows(listing, spectrum_only=False)
    assert (row["sample_id"], row["n_datasets"]) == (NO_SAMPLE, 2)
    assert listing_sample_ids(listing) == {NO_SAMPLE}


def test_sample_map_list():
    (hint,) = sample_map_list(LISTING, None, False, None)
    assert "Select a sample" in hint.children
    heading, buttons = sample_map_list(LISTING, "C-29", False, "C-29 Map 2")
    assert heading.children == "Maps of C-29"
    assert [(b.children, b.outline) for b in buttons.children] == [
        ("C-29 Map 1", True),
        ("C-29 Map 2", False),
    ]


def test_update_sample_rows_follows_the_filters(page):
    _trigger((page._SAMPLEFILTER_ID, "data"))
    rows, columns, selected = page.update_sample_rows(
        LISTING, False, None, ["Diorite"], False, [], sample_state("C-29")
    )
    assert [r["sample_id"] for r in rows] == ["C-29"]
    assert selected == {"ids": ["C-29"]}
    assert "Maps" in [c.get("headerName") for c in columns]


@pytest.mark.parametrize(
    ("dataset", "expected"),
    [("C-12", None), ("C-29 Map 1", no_update), (None, no_update)],
)
def test_a_sample_row_picked_drops_a_dataset_of_another_sample(page, dataset, expected):
    _trigger((page._SAMPLEGRID_ID, "selectedRows"))
    state, value, rows = page.sync_active_sample(
        sample_state("C-12"), dataset, [{"sample_id": "C-29"}], LISTING
    )
    assert state == sample_state("C-29")
    assert value is expected
    assert rows is no_update


def test_a_dataset_picked_sets_its_sample(page):
    _trigger((page._DROPDOWN_ID, "value"))
    assert page.sync_active_sample(
        sample_state("C-12"), "C-29 Map 1", [{"sample_id": "C-12"}], LISTING
    ) == (sample_state("C-29"), no_update, {"ids": ["C-29"]})


def test_an_emptied_dataset_or_grid_selection_keeps_the_sample(page):
    state = sample_state("C-29")
    row = [{"sample_id": "C-29"}]
    for trigger in (page._DROPDOWN_ID, "value"), (page._SAMPLEGRID_ID, "selectedRows"):
        _trigger(trigger)
        assert page.sync_active_sample(state, None, row, LISTING) == (no_update,) * 3
    # the grid hiding the active row is not answered by selecting it again
    assert page.sync_active_sample(state, None, [], LISTING) == (no_update,) * 3


def test_a_sample_set_elsewhere_moves_the_grid_and_drops_a_foreign_dataset(page):
    _trigger((page._SAMPLE_ID, "data"))
    assert page.sync_active_sample(
        sample_state("C-29"), "C-12", [{"sample_id": "C-12"}], LISTING
    ) == (no_update, None, {"ids": ["C-29"]})
    assert page.sync_active_sample(
        sample_state(), "C-12", [{"sample_id": "C-12"}], LISTING
    ) == (no_update, no_update, [])


def test_a_map_click_that_picks_sample_and_dataset_together(page):
    _trigger((page._SAMPLE_ID, "data"), (page._DROPDOWN_ID, "value"))
    assert page.sync_active_sample(sample_state("C-12"), "C-12", [], LISTING) == (
        no_update,
        no_update,
        {"ids": ["C-12"]},
    )


def test_hydrate_selection_restores_the_sample(page):
    # without a dataset, the stored sample
    assert page.hydrate_selection({}, LISTING, {"selected_sample": "C-29"}) == (
        no_update,
        no_update,
        sample_state("C-29"),
    )
    # with one, its sample, whatever the store says
    store = {"selected_sample": "C-29", "selected_dataset": "C-12"}
    assert page.hydrate_selection({}, LISTING, store)[2] == sample_state("C-12")


def test_the_metadata_panel_shows_the_active_sample(page, mocker):
    sisi = _mock_interface(mocker, page)
    _, md, footer, store = page.update_selected_dataset(
        None, sample_state("C-29"), {}, LISTING, False
    )
    sisi.get_combined_image_metadata.assert_not_called()
    assert md.children[0].children == "Sample C-29"
    assert md.children[-1].children == "2 maps"
    assert footer == []
    assert store["selected_sample"] == "C-29"


def test_the_metadata_panel_lists_stacked_samples(page, mocker):
    _mock_interface(mocker, page)
    _, md, *_ = page.update_selected_dataset(
        None, sample_state(choices=["C-12", "C-29"]), {}, LISTING, False
    )
    items = md.children[1].children
    assert [item.children for item in items] == ["C-12", "C-29"]


def test_a_box_selection_drops_an_active_sample_outside_it(page):
    _trigger((page._MAP_ID, "selectedData"))
    selected = {"points": [{"curveNumber": 1, "customdata": ["x", "C-29"]}]}
    args = (selected, None, 0, LISTING, [], False, None, None)
    assert page.filter_table_from_map(*args, sample_state("C-12"))[3] == sample_state()
    assert page.filter_table_from_map(*args, sample_state("C-29"))[3] is no_update


def test_clear_and_a_listing_without_the_sample_drop_it(page):
    args = (None, None, 1, LISTING, [], False, None, None)
    _trigger((page.tableIDs.clearsamples.indexed, "n_clicks"))
    assert page.filter_table_from_map(*args, sample_state("C-12"))[3] == sample_state()
    _trigger((page._LISTSTORE_ID, "data"))
    assert page.filter_table_from_map(*args, sample_state("C-12"))[3] is no_update
    assert page.filter_table_from_map(*args, sample_state("gone"))[3] == sample_state()


def test_an_active_sample_moves_and_rings_the_map(page):
    state = sample_state("C-29")
    focus = page.focus_map_on_selection(None, state, LISTING, None)
    assert focus == {"sample": "C-29", "at": None, "n": 1}
    assert page.focus_map_on_selection(None, state, LISTING, focus) is no_update
    fig = page.update_map_figure(
        LISTING, "Satellite", None, None, [], focus, "samples", None, state
    )
    assert list(fig.data[0].lat) == [-51.0]


def test_full_dataset_view_holds_when_the_dataset_is_dropped(page):
    state = sample_state("C-29")
    focus = page.zoom_to_extent(1, None, "C-29 Map 1", state)
    assert page.focus_map_on_selection(None, state, LISTING, focus) == {
        **focus,
        "at": None,
    }


def test_the_table_in_view_dims_the_map_and_is_counted(page):
    samples = [{"sample_id": "C-12"}]
    fig = page.update_map_figure(
        LISTING, "Satellite", None, None, [], None, "samples", samples, None
    )
    assert fig.data[1].selectedpoints == (0,)
    assert page.update_table_count(None, LISTING, False, "samples", samples) == (
        "1 of 3 samples"
    )
    assert page.show_view("samples") == (False, True)
    assert page.show_view("datasets") == (True, False)
