"""The sample and dataset tables of the data selection page.

The page shows one of two views (the `view` toggle). "Datasets" is a flat table
of the listing. "Samples" has one row per sample with the maps (or spectra,
following the Maps / Spectra control) of the active sample listed below it:
grouping rows in the grid needs AG Grid Enterprise. Both views share the search
box and the filters above them.

The active sample is held in the `sample` store as
``{"sample": id or None, "choices": [ids]}``, where ``choices`` are samples
stacked on one spot of the map that are still to be chosen between. Datasets the
listing assigns no sample to are gathered under `NO_SAMPLE`, so that they can be
reached without a sample sheet.

In the dataset view there is one row per dataset of the current listing, joined to the sample sheet record
of the sample it belongs to, so the listing can be searched, sorted and
filtered on what the sheet says about a sample. A dataset the sheet does not
know still gets a row, with those cells left blank.

The table is another rendering of the dataset selector rather than a second
selector: the listing store, the mode control, the refresh button and the
selection itself carry `datasetSelectorLayoutIDs` ids, so the callbacks the
selector shares with the working-directory picker act on the table unchanged.
The selection is still a (hidden) dropdown, because those callbacks write its
``options`` and ``value``; the grid's selected row is kept in step with it by
the page. The mode control is a two-button group here instead of a switch, but
has the same id and the same boolean ``value``.

Filtering happens in two places. The controls above the grid (group, type,
"has location" and the samples picked on the map) decide which rows the grid is
given, which is plain python and is what `filter_rows` does; the search box and
the column header filters narrow those rows in the browser. The grid reports
what is left as ``virtualRowData``, which is what the row count and the map
read.
"""

import math
from typing import Any

import dash_ag_grid as dag
import dash_bootstrap_components as dbc
from dash import dcc, html

from spectra_inspector.components.dataset_selector import (
    dataset_names,
    datasetSelectorLayoutIDs,
    dropdown_options,
    initial_listing,
    list_store_data,
    natural_key,
    refresh_button,
)
from spectra_inspector.components.layout_ids import ID, indexedLayoutIDMapper
from spectra_inspector.utilities.interface import SpectraInspectorServerInterface
from spectra_inspector.utilities.model import AvailableDatasets

MODE_OPTIONS = [
    {"label": "Maps", "value": False},
    {"label": "Spectra", "value": True},
]

# the row that stands for the datasets without a sample
NO_SAMPLE = "(no sample)"

SAMPLES_VIEW = "samples"
DATASETS_VIEW = "datasets"
VIEW_OPTIONS = [
    {"label": "Samples", "value": SAMPLES_VIEW},
    {"label": "Datasets", "value": DATASETS_VIEW},
]

# field, header, minimum width in pixels
_TEXT_COLUMNS = (
    ("name", "Name", 170),
    ("sample_id", "Sample", 100),
    ("group_name", "Group", 150),
    ("sample_type", "Type", 150),
    ("description", "Description", 170),
)
# field, header, minimum width in pixels, digits shown
_NUMBER_COLUMNS = (
    ("elevation", "Elevation (m)", 125, 0),
    ("lat", "Lat", 105, 5),
    ("lon", "Lon", 105, 5),
)


def _number_formatter(digits: int) -> dict[str, str]:
    return {
        "function": f"params.value == null ? '' : params.value.toFixed({digits})",
    }


COLUMN_DEFS: list[dict[str, Any]] = [
    *(
        {
            "field": field,
            "headerName": header,
            "filter": "agTextColumnFilter",
            "comparator": {"function": "naturalCompare"},
            "tooltipField": field,
            "minWidth": width,
            # the one column that says which row this is stays in view
            "pinned": "left" if field == "name" else None,
        }
        for field, header, width in _TEXT_COLUMNS
    ),
    *(
        {
            "field": field,
            "headerName": header,
            "filter": "agNumberColumnFilter",
            "valueFormatter": _number_formatter(digits),
            "type": "rightAligned",
            "minWidth": width,
        }
        for field, header, width, digits in _NUMBER_COLUMNS
    ),
]


def sample_column_defs(spectrum_only: bool) -> list[dict[str, Any]]:
    columns = {column["field"]: column for column in COLUMN_DEFS}
    return [
        {**columns["sample_id"], "pinned": "left"},
        columns["group_name"],
        columns["sample_type"],
        columns["description"],
        {
            "field": "n_datasets",
            "headerName": "Spectra" if spectrum_only else "Maps",
            "filter": "agNumberColumnFilter",
            "type": "rightAligned",
            "minWidth": 90,
        },
        columns["lat"],
        columns["lon"],
        # the dataset names, for the search box alone
        {"field": "datasets", "hide": True},
    ]


class datasetTableLayoutIDs(indexedLayoutIDMapper, base="dataset-table"):
    grid = ID()
    search = ID()
    groups = ID()
    types = ID()
    located = ID()
    samplefilter = ID()
    sampledisplay = ID()
    samplebadge = ID()
    clearsamples = ID()
    count = ID()
    view = ID()
    sample = ID()
    samplegrid = ID()
    samplesview = ID()
    datasetsview = ID()
    samplemaps = ID()
    mapitem = ID()
    choice = ID()


def sample_state(sample: str | None = None, choices: list[str] | None = None) -> dict:
    """The contents of the active sample store."""
    return {"sample": sample, "choices": list(choices or [])}


def _text(value: Any) -> str:
    """A sample sheet cell as text. The server stringifies an empty cell, so
    the spellings of "nothing" are blanked here."""
    if value is None:
        return ""
    text = str(value).strip()
    if text.lower() in ("nan", "none", "null"):
        return ""
    return text


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def table_rows(listing: dict[str, Any] | None, spectrum_only: bool) -> list[dict]:
    """One row per dataset of the listing store's contents, in the mode's
    order, carrying the sample sheet record of its sample where there is one."""
    listing = listing or {}
    meta = listing.get("sample_metadata") or {}
    map_samples = meta.get("map_samples") or {}
    records = {r.get("sample_id"): r for r in meta.get("records") or []}

    rows = []
    for name in dataset_names(listing, spectrum_only):
        sample_id = map_samples.get(name)
        record = records.get(sample_id) or {}
        rows.append(
            {
                "name": name,
                "sample_id": _text(sample_id),
                "group_name": _text(record.get("group_name")),
                "sample_type": _text(record.get("sample_type")),
                "description": _text(record.get("description")),
                "lat": _number(record.get("lat")),
                "lon": _number(record.get("lon")),
                "elevation": _number(record.get("elevation")),
            }
        )
    return rows


def sample_of(listing: dict[str, Any] | None, name: str) -> str:
    """The sample a dataset is listed under."""
    meta = (listing or {}).get("sample_metadata") or {}
    return (meta.get("map_samples") or {}).get(name) or NO_SAMPLE


def sample_datasets(
    listing: dict[str, Any] | None, sample_id: str, spectrum_only: bool
) -> list[str]:
    return [
        name
        for name in dataset_names(listing or {}, spectrum_only)
        if sample_of(listing, name) == sample_id
    ]


def listing_sample_ids(listing: dict[str, Any] | None) -> set[str]:
    """Every sample with a row: those of the sheet's records and those of the
    datasets in either mode."""
    meta = (listing or {}).get("sample_metadata") or {}
    ids = {str(r["sample_id"]) for r in meta.get("records") or []}
    for spectrum_only in (False, True):
        ids.update(
            sample_of(listing, name)
            for name in dataset_names(listing or {}, spectrum_only)
        )
    return ids


def sample_row(
    listing: dict[str, Any] | None, sample_id: str, spectrum_only: bool
) -> dict:
    meta = (listing or {}).get("sample_metadata") or {}
    record: dict = next(
        (r for r in meta.get("records") or [] if str(r["sample_id"]) == sample_id),
        {},
    )
    names = sample_datasets(listing, sample_id, spectrum_only)
    return {
        "sample_id": sample_id,
        "group_name": _text(record.get("group_name")),
        "sample_type": _text(record.get("sample_type")),
        "description": _text(record.get("description")),
        "lat": _number(record.get("lat")),
        "lon": _number(record.get("lon")),
        "elevation": _number(record.get("elevation")),
        "n_datasets": len(names),
        "datasets": " ".join(names),
    }


def sample_rows(listing: dict[str, Any] | None, spectrum_only: bool) -> list[dict]:
    """One row per sample, in natural order with `NO_SAMPLE` last."""
    ids = sorted(listing_sample_ids(listing), key=natural_key)
    ids.sort(key=lambda sample_id: sample_id == NO_SAMPLE)
    return [sample_row(listing, sample_id, spectrum_only) for sample_id in ids]


def sample_map_list(
    listing: dict[str, Any] | None,
    sample_id: str | None,
    spectrum_only: bool,
    selected: str | None,
) -> list:
    """The active sample's datasets, each a button that selects it."""
    kind = "spectra" if spectrum_only else "maps"
    if not sample_id:
        return [
            html.Div(f"Select a sample to list its {kind}.", className="text-muted")
        ]
    names = sample_datasets(listing, sample_id, spectrum_only)
    if not names:
        return [html.Div(f"{sample_id} has no {kind}.", className="text-muted")]
    ids = datasetTableLayoutIDs(index=0)
    return [
        html.Div(f"{kind.capitalize()} of {sample_id}", className="fw-bold"),
        html.Div(
            [
                dbc.Button(
                    name,
                    id=ids.mapitem.at(name),
                    color="primary",
                    outline=name != selected,
                    size="sm",
                    n_clicks=0,
                )
                for name in names
            ],
            className="si-sample-maps",
        ),
    ]


def has_location(row: dict) -> bool:
    return row.get("lat") is not None and row.get("lon") is not None


def facet_values(rows: list[dict], field: str) -> list[str]:
    """The distinct non-blank values of a column, for its filter dropdown."""
    return sorted({row[field] for row in rows if row.get(field)})


def filter_rows(
    rows: list[dict],
    groups: list[str] | None = None,
    types: list[str] | None = None,
    located_only: bool = False,
    samples: list[str] | None = None,
) -> list[dict]:
    """The rows passing the controls above the grid.

    A group or type that no row carries is ignored rather than matching
    nothing: the dropdowns keep their value across a change of listing, and a
    leftover from the previous one should not empty the table.
    """
    known_groups = set(facet_values(rows, "group_name"))
    known_types = set(facet_values(rows, "sample_type"))
    group_set = set(groups or []) & known_groups
    type_set = set(types or []) & known_types
    sample_set = set(samples or [])

    kept = []
    for row in rows:
        if group_set and row["group_name"] not in group_set:
            continue
        if type_set and row["sample_type"] not in type_set:
            continue
        if located_only and not has_location(row):
            continue
        if sample_set and row["sample_id"] not in sample_set:
            continue
        kept.append(row)
    return kept


def count_label(
    n_shown: int,
    n_total: int,
    truncated: bool = False,
    spectrum_only: bool = False,
    samples: bool = False,
) -> str:
    """The line under the grid: how many rows survive the filters, and a note
    when the listing itself is only the first part of what is on disk."""
    if samples:
        kind = "sample" if n_total == 1 else "samples"
    elif spectrum_only:
        kind = "spectrum" if n_total == 1 else "spectra"
    else:
        kind = "dataset" if n_total == 1 else "datasets"
    if n_shown == n_total:
        label = f"{n_total} {kind}"
    else:
        label = f"{n_shown} of {n_total} {kind}"
    if truncated and samples:
        label += " (the scan stopped at the server's dataset limit)"
    elif truncated:
        label += (
            f" (the first {n_total} found: the scan stopped at the server's "
            "dataset limit)"
        )
    return label


def sample_filter_label(samples: list[str] | None) -> str:
    samples = samples or []
    if len(samples) == 1:
        return f"Map selection: {samples[0]}"
    return f"Map selection: {len(samples)} samples"


def _facet_dropdown(
    component_id: dict, placeholder: str, options: list[str]
) -> dcc.Dropdown:
    # the options are rendered with the layout rather than left to the page's
    # callback: a persisted value restored against an empty list is dropped.
    return dcc.Dropdown(
        options,
        id=component_id,
        multi=True,
        placeholder=placeholder,
        persistence=True,
        persistence_type="memory",
        # see dataset_selector: the control is white in both themes
        style={"minWidth": "9rem", "color": "#212529"},
    )


def dataset_table(
    sisi: SpectraInspectorServerInterface,
    component_index: int = 0,
) -> tuple[html.Div, AvailableDatasets | None]:
    IDS = datasetTableLayoutIDs(index=component_index)
    selector_ids = datasetSelectorLayoutIDs(index=component_index)

    datasets = initial_listing(sisi)

    if datasets is None:
        return (
            html.Div(["Could not connect to spectra_inspector_server backend."]),
            None,
        )

    listing = list_store_data(datasets)
    rows = table_rows(listing, spectrum_only=False)

    state = html.Div(
        [
            dcc.Store(
                id=selector_ids.liststore.indexed,
                storage_type="memory",
                data=listing,
            ),
            dcc.Store(
                id=IDS.samplefilter.indexed,
                storage_type="memory",
                data=[],
            ),
            dcc.Store(
                id=IDS.sample.indexed,
                storage_type="memory",
                data=sample_state(),
            ),
            dcc.Dropdown(
                dropdown_options(dataset_names(listing, spectrum_only=False)),
                id=selector_ids.dropdown.indexed,
                value=None,
            ),
        ],
        hidden=True,
    )

    toolbar = html.Div(
        [
            dbc.RadioItems(
                id=IDS.view.indexed,
                options=VIEW_OPTIONS,
                value=SAMPLES_VIEW,
                persistence=True,
                persistence_type="memory",
                className="btn-group si-button-radio",
                input_class_name="btn-check",
                label_class_name="btn btn-outline-secondary",
                label_checked_class_name="active",
            ),
            dbc.Input(
                id=IDS.search.indexed,
                type="search",
                placeholder="Search…",
                persistence=True,
                persistence_type="memory",
                style={"maxWidth": "14rem"},
            ),
            dbc.RadioItems(
                id=selector_ids.spectrumonly.indexed,
                options=MODE_OPTIONS,
                value=False,
                className="btn-group si-button-radio",
                input_class_name="btn-check",
                label_class_name="btn btn-outline-secondary",
                label_checked_class_name="active",
            ),
            _facet_dropdown(
                IDS.groups.indexed,
                "Group",
                facet_values(rows, "group_name"),
            ),
            _facet_dropdown(
                IDS.types.indexed,
                "Type",
                facet_values(rows, "sample_type"),
            ),
            dbc.Checkbox(
                id=IDS.located.indexed,
                label="Has location",
                value=False,
                persistence=True,
                persistence_type="memory",
                className="mb-0",
            ),
            html.Div(
                [
                    html.Span(
                        [
                            dbc.Badge("", id=IDS.samplebadge.indexed, pill=True),
                            dbc.Button(
                                "Clear",
                                id=IDS.clearsamples.indexed,
                                color="link",
                                size="sm",
                                n_clicks=0,
                                # assets/dataset_table.js presses it for a
                                # click on the map that hits no sample
                                className="si-map-clear",
                            ),
                        ],
                        id=IDS.sampledisplay.indexed,
                        hidden=True,
                    ),
                    refresh_button(selector_ids),
                ],
                className="si-dataset-toolbar-end ms-auto",
            ),
        ],
        className="si-dataset-toolbar",
    )

    grid = dag.AgGrid(
        id=IDS.grid.indexed,
        columnDefs=COLUMN_DEFS,
        rowData=rows,
        getRowId="params.data.name",
        defaultColDef={"sortable": True, "resizable": True},
        columnSize="responsiveSizeToFit",
        dashGridOptions={
            "rowSelection": {
                "mode": "singleRow",
                "checkboxes": False,
                "enableClickSelection": True,
            },
            "animateRows": False,
            "enableCellTextSelection": True,
            "ensureDomOrder": True,
            "tooltipShowDelay": 500,
            "localeText": {"noRowsToShow": "No datasets to show."},
        },
        className="si-grid si-dataset-grid",
        style={"height": "26rem", "width": "100%"},
    )

    samples = sample_rows(listing, spectrum_only=False)
    samplegrid = dag.AgGrid(
        id=IDS.samplegrid.indexed,
        columnDefs=sample_column_defs(spectrum_only=False),
        rowData=samples,
        getRowId="params.data.sample_id",
        defaultColDef={"sortable": True, "resizable": True},
        columnSize="responsiveSizeToFit",
        dashGridOptions={
            "rowSelection": {
                "mode": "singleRow",
                "checkboxes": False,
                "enableClickSelection": True,
            },
            "includeHiddenColumnsInQuickFilter": True,
            "animateRows": False,
            "enableCellTextSelection": True,
            "ensureDomOrder": True,
            "tooltipShowDelay": 500,
            "localeText": {"noRowsToShow": "No samples to show."},
        },
        className="si-grid si-dataset-grid",
        style={"height": "22rem", "width": "100%"},
    )
    views = [
        html.Div(
            [
                samplegrid,
                html.Div(
                    sample_map_list(listing, None, False, None),
                    id=IDS.samplemaps.indexed,
                    className="mt-2",
                ),
            ],
            id=IDS.samplesview.indexed,
        ),
        html.Div(grid, id=IDS.datasetsview.indexed, hidden=True),
    ]

    footer = html.Div(
        [
            html.Span(
                count_label(
                    len(samples),
                    len(samples),
                    truncated=listing["truncated"],
                    samples=True,
                ),
                id=IDS.count.indexed,
                className="text-muted small",
            ),
        ],
        className="si-dataset-footer",
    )

    layout = html.Div(
        [state, toolbar, *views, footer],
        id=IDS.div.indexed,
        className="si-dataset-table",
    )
    return layout, datasets
