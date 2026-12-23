"""The data selection page: the sample map beside the metadata of the selected
dataset, and the dataset table across the page below them. Above the metadata
is the sample panel (``components/sample_panel.py``).

The selection is the value of the (hidden) dataset dropdown, which
`update_selected_dataset` carries into the user store; everything else on the
page is a view of it. The table and the map are linked through the grid's
``virtualRowData``, the rows left after every filter: `update_map_figure` dims
the samples that have no row left, and picking samples on the map
(`filter_table_from_map`) is one more filter on the table.
"""

import dash
import dash_bootstrap_components as dbc
from dash import (
    ClientsideFunction,
    Input,
    Output,
    State,
    callback,
    clientside_callback,
    ctx,
    html,
    no_update,
    set_props,
)

from spectra_inspector.components import (
    datasetSelectorLayoutIDs,
    directory_selector,
    directorySelectorLayoutIDs,
    sample_map,
)
from spectra_inspector.components.dataset_selector import (
    dataset_names,
    dropdown_options,
    list_store_data,
    resolve_spectrum_only,
    session_listing,
)
from spectra_inspector.components.dataset_table import (
    count_label,
    dataset_table,
    datasetTableLayoutIDs,
    facet_values,
    filter_rows,
    sample_filter_label,
    table_rows,
)
from spectra_inspector.components.nested_accordian import nested_accordian
from spectra_inspector.components.sample_panel import (
    image_caption,
    image_options,
    map_list,
    sample_map_names,
    sample_panel,
    samplePanelLayoutIDs,
)
from spectra_inspector.logging import spectraLogger
from spectra_inspector.settings import Settings
from spectra_inspector.user_store_model import (
    USER_STORE_DIV_ID,
    UserStore,
    updateDataStore,
)
from spectra_inspector.utilities.export_metadata import (
    sample_metadata_display_dict,
    sample_record,
)
from spectra_inspector.utilities.interface import (
    LOAD_ERRORS,
    SpectraInspectorServerInterface,
    loadFailure,
)
from spectra_inspector.utilities.model import AvailableDatasets
from spectra_inspector.utilities.sample_url import sample_name_to_url

dash.register_page(__name__, path="/", order=0)

_basemapIDs = sample_map.sampleMapLayoutIDs()


selectorIDs = datasetSelectorLayoutIDs(index=0)
tableIDs = datasetTableLayoutIDs(index=0)
dirSelectorIDs = directorySelectorLayoutIDs(index=0)
panelIDs = samplePanelLayoutIDs(index=0)

_MAP_ID = _basemapIDs.samplemap.at(0)
_MAP_STYLE_ID = _basemapIDs.dropdown.at(0)
_MAP_FOCUS_ID = _basemapIDs.focus.at(0)
_MAP_EXTENT_ID = _basemapIDs.extent.at(0)
_DROPDOWN_ID = selectorIDs.dropdown.indexed
_LISTSTORE_ID = selectorIDs.liststore.indexed
_MODE_ID = selectorIDs.spectrumonly.indexed
_GRID_ID = tableIDs.grid.indexed
_SAMPLEFILTER_ID = tableIDs.samplefilter.indexed

# the id types of the controls that filter the table's rows
_FILTER_TYPES = frozenset(
    {tableIDs.groups, tableIDs.types, tableIDs.located, tableIDs.samplefilter}
)


def inspector_href(dataset: str | None, spectrum_only: bool) -> str:
    """The inspector's URL for a dataset. The inspector renders its own
    selector from the URL, so the mode rides along: the user store is not
    readable at layout time."""
    url_sample = sample_name_to_url(dataset) if dataset else "none"
    href = f"/inspector/{url_sample}"
    if spectrum_only:
        href += "?spectrum_only=true"
    return href


def open_inspector_link(dataset: str, spectrum_only: bool) -> dbc.NavLink:
    return dbc.NavLink(
        dbc.Button(
            ["Open in inspector ", html.I(className="fa fa-arrow-right")],
            color="primary",
            size="sm",
        ),
        href=inspector_href(dataset, spectrum_only),
        className="p-0",
    )


def active_dataset_display(dataset: str | None, spectrum_only: bool) -> list:
    """What the page header says about the selection, with the way into the
    inspector next to it."""
    if not dataset:
        return [html.Span("No dataset selected.", className="text-muted")]
    return [
        html.Span("Active:", className="fw-bold"),
        dbc.Badge(
            dataset,
            color="warning",
            className="fs-6",
            # the themes' own "dark" text colours are too faint on the badge
            style={"color": "#212529"},
        ),
        open_inspector_link(dataset, spectrum_only),
    ]


def metadata_footer(dataset: str | None, spectrum_only: bool) -> list:
    """The way into the inspector again, below the metadata. Empty without a
    selection, which hides the footer (assets/layout.css)."""
    if not dataset:
        return []
    return [open_inspector_link(dataset, spectrum_only)]


def sample_summary(dataset: str, sample_metadata: dict | None) -> html.Div:
    """One line of what the sample sheet says about a dataset's sample, with
    the description underneath."""
    record = sample_record(sample_metadata, dataset) or {}
    rows = table_rows(
        {
            "available_files": [dataset],
            "sample_metadata": {
                "records": [record] if record else [],
                "map_samples": (sample_metadata or {}).get("map_samples"),
            },
        },
        spectrum_only=False,
    )
    row = rows[0]

    parts = [dataset]
    if row["sample_id"] and row["sample_id"] != dataset:
        parts.append(f"sample {row['sample_id']}")
    if row["group_name"]:
        parts.append(f"group {row['group_name']}")
    if row["sample_type"]:
        parts.append(row["sample_type"])
    if row["lat"] is not None and row["lon"] is not None:
        parts.append(f"{row['lat']:.5f}, {row['lon']:.5f}")
    if row["elevation"] is not None:
        parts.append(f"{row['elevation']:.0f} m")

    children = [html.Div(" · ".join(parts), className="fw-bold")]
    if row["description"]:
        children.append(html.Div(row["description"], className="text-muted"))
    return html.Div(children, className="mb-2")


def metadata_placeholder() -> html.Div:
    return html.Div(
        "Select a dataset in the table to see its metadata.",
        className="text-muted",
    )


def layout(**kwargs) -> html.Div:  # noqa: ARG001

    sisi = SpectraInspectorServerInterface()
    _dataset_table, available_data = dataset_table(sisi)

    base_map, _ = sample_map.get_layout(available_data=available_data)

    header = html.Div(
        [
            html.H1("Data selection", className="mb-0 me-auto"),
            html.Div(
                active_dataset_display(None, spectrum_only=False),
                id="nav-link-loader-div",
                className="si-active-dataset",
            ),
        ],
        className="si-active-dataset mb-3",
    )

    _layout = html.Div(
        [
            header,
            directory_selector(component_index=0),
            dbc.Row(
                [
                    dbc.Col(dbc.Card(dbc.CardBody(base_map)), xs=12, xl=7),
                    dbc.Col(
                        # as tall as the map beside it, the body scrolling past
                        # that above the footer
                        dbc.Card(
                            [
                                dbc.CardBody(
                                    [
                                        sample_panel(component_index=0),
                                        html.Div(
                                            metadata_placeholder(),
                                            id="metadata-display",
                                        ),
                                    ]
                                ),
                                dbc.CardFooter(
                                    metadata_footer(None, spectrum_only=False),
                                    id="metadata-footer",
                                ),
                            ],
                            className="si-dataset-metadata",
                        ),
                        xs=12,
                        xl=5,
                    ),
                ],
                className="g-3 mt-0",
            ),
            dbc.Card(dbc.CardBody(_dataset_table), className="mt-3"),
        ]
    )
    return _layout


@callback(
    Output("nav-link-loader-div", "children"),
    Output("metadata-display", "children"),
    Output("metadata-footer", "children"),
    Output(USER_STORE_DIV_ID, "data"),
    Input(_DROPDOWN_ID, "value"),
    State(USER_STORE_DIV_ID, "data"),
    State(_LISTSTORE_ID, "data"),
    State(_MODE_ID, "value"),
    prevent_initial_call=True,
)
def update_selected_dataset(
    input_value: str | None,
    current_user_data: dict,
    listing: dict | None,
    spectrum_only_switch: bool | None = False,
):
    """Carry the selection into the user store and show its metadata.

    This must not write the listing store: the table's rows, and through them
    the selection, are derived from that store, so an edge from the selection
    back to it would close a dependency cycle. `refresh_listing` does that.
    """
    sisi = SpectraInspectorServerInterface()

    current_user_data = current_user_data or {}
    dir_sync = UserStore(**current_user_data).directory_sync()
    spectrum_only = resolve_spectrum_only(current_user_data, spectrum_only_switch)

    has_input = input_value and input_value != "none"

    new_user_data = updateDataStore(current_user_data, "selected_dataset", input_value)
    new_user_data = updateDataStore(new_user_data, "spectrum_only", spectrum_only)
    if listing is not None and session_listing(current_user_data) is None:
        # the sample sheet records of the listing the selection was made from.
        # A desktop session already holds its own, and on a fresh mount the
        # listing store may not have caught up with it yet.
        new_user_data = updateDataStore(
            new_user_data, "sample_metadata", listing.get("sample_metadata")
        )

    meta_json_str: str = "{}"
    if has_input:
        meta = sisi.get_combined_image_metadata(
            input_value, directory_sync=dir_sync, spectrum_only=spectrum_only
        )
        meta_json_str = meta.model_dump_json()
        sample_metadata = new_user_data.get("sample_metadata")
        # the same dict the summary export writes out
        meta_dict = sample_metadata_display_dict(meta, sample_metadata, input_value)
        md = [
            sample_summary(input_value, sample_metadata),
            nested_accordian(meta_dict),
        ]
    else:
        md = metadata_placeholder()
    new_user_data = updateDataStore(new_user_data, "metadata_json", meta_json_str)

    dataset = input_value if has_input else None
    active = active_dataset_display(dataset, spectrum_only)
    footer = metadata_footer(dataset, spectrum_only)

    return active, md, footer, new_user_data


@callback(
    Output(panelIDs.store.indexed, "data"),
    Output(panelIDs.div.indexed, "hidden"),
    Output(panelIDs.images.indexed, "hidden"),
    Output(panelIDs.switcherblock.indexed, "hidden"),
    Output(panelIDs.switcher.indexed, "options"),
    Output(panelIDs.switcher.indexed, "value"),
    Output(panelIDs.maps.indexed, "children"),
    Input(_DROPDOWN_ID, "value"),
    State(_LISTSTORE_ID, "data"),
    State(USER_STORE_DIV_ID, "data"),
    State(panelIDs.store.indexed, "data"),
    prevent_initial_call=True,
)
def update_sample_panel(
    selected: str | None,
    listing: dict | None,
    user_data: dict | None,
    shown: dict | None,
):
    """Point the sample panel at the sample of the active dataset.

    Another dataset of the sample already shown leaves the panel alone, so the
    image picked stays up. A failed request is not remembered in the panel's
    store, so selecting again asks again.
    """
    # a desktop session's listing reaches the listing store after mount
    listing = session_listing(user_data) or listing
    map_samples = _listing_metadata(listing).get("map_samples") or {}
    sample = map_samples.get(selected) if selected else None
    if sample is None:
        return None, True, True, True, [], None, []

    dir_sync = UserStore(**(user_data or {})).directory_sync()
    key = [sample, dir_sync]
    if shown and shown["key"] == key:
        return (no_update,) * 7

    note = None
    failed = False
    images: list[dict] = []
    try:
        found = SpectraInspectorServerInterface().get_sample_images(
            sample, directory_sync=dir_sync
        )
        images = [image.model_dump() for image in found.images]
    except LOAD_ERRORS as err:
        spectraLogger.warning("Could not list the images of %s: %s", sample, err)
        note = f"Could not list images. {loadFailure.from_exception(err).message}"
        failed = True

    store = None if failed else {"sample": sample, "key": key, "images": images}
    if not images:
        maps = map_list(sample, sample_map_names(listing, sample), note)
        return store, False, True, True, [], None, maps
    options = image_options(images)
    return store, False, False, len(images) < 2, options, images[0]["path"], []


@callback(
    Output(panelIDs.image.indexed, "src"),
    Output(panelIDs.caption.indexed, "children"),
    Output(panelIDs.modaltitle.indexed, "children"),
    Input(panelIDs.store.indexed, "data"),
    Input(panelIDs.switcher.indexed, "value"),
    State(USER_STORE_DIV_ID, "data"),
    prevent_initial_call=True,
)
def show_sample_image(shown: dict | None, path: str | None, user_data: dict | None):
    """Fetch the image the panel's switcher is on."""
    images = shown["images"] if shown else []
    image = next((i for i in images if i["path"] == path), None)
    if shown is None or image is None:
        return None, "", ""
    try:
        src = SpectraInspectorServerInterface().get_sample_image(
            shown["sample"],
            image["path"],
            directory_sync=UserStore(**(user_data or {})).directory_sync(),
        )
    except LOAD_ERRORS as err:
        spectraLogger.warning("Could not load %s: %s", path, err)
        failure = loadFailure.from_exception(err).message
        return None, f"Could not load {image['name']}. {failure}", ""
    return src, image_caption(image), image["name"]


# in the browser, which already holds the image
clientside_callback(
    """
    function (n_clicks, src) {
        if (!n_clicks || !src) {
            return [window.dash_clientside.no_update,
                    window.dash_clientside.no_update];
        }
        return [true, src];
    }
    """,
    Output(panelIDs.modal.indexed, "is_open"),
    Output(panelIDs.modalimage.indexed, "src"),
    Input(panelIDs.open.indexed, "n_clicks"),
    State(panelIDs.image.indexed, "src"),
    prevent_initial_call=True,
)


@callback(
    Output(_LISTSTORE_ID, "data", allow_duplicate=True),
    Output(_DROPDOWN_ID, "options"),
    Output(_DROPDOWN_ID, "value"),
    Output(USER_STORE_DIV_ID, "data", allow_duplicate=True),
    Input(selectorIDs.refresh.indexed, "n_clicks"),
    State(USER_STORE_DIV_ID, "data"),
    State(_MODE_ID, "value"),
    prevent_initial_call=True,
)
def refresh_listing(
    n_clicks: int | None,
    current_user_data: dict | None,
    spectrum_only_switch: bool | None = False,
):
    """Ask the server to rescan, and start over from the new listing.

    The selection is cleared with it, which chains `update_selected_dataset`
    after this callback whenever there was one, so that it reads the user
    store written here rather than a snapshot from before.
    """
    if not n_clicks:
        return no_update, no_update, no_update, no_update

    current_user_data = current_user_data or {}
    dir_sync = UserStore(**current_user_data).directory_sync()
    spectrum_only = resolve_spectrum_only(current_user_data, spectrum_only_switch)

    sisi = SpectraInspectorServerInterface()
    available = sisi.get_available_datasets(refresh_db=True, directory_sync=dir_sync)
    listing = list_store_data(available)

    new_user_data = updateDataStore(
        current_user_data, "sample_metadata", listing["sample_metadata"]
    )
    new_user_data = updateDataStore(new_user_data, "selected_dataset", "none")
    new_user_data = updateDataStore(new_user_data, "metadata_json", "")

    options = dropdown_options(dataset_names(listing, spectrum_only))
    return listing, options, None, new_user_data


@callback(
    Output(_DROPDOWN_ID, "options", allow_duplicate=True),
    Output(_DROPDOWN_ID, "value", allow_duplicate=True),
    Input(_LISTSTORE_ID, "id"),
    State(_LISTSTORE_ID, "data"),
    State(USER_STORE_DIV_ID, "data"),
    prevent_initial_call="initial_duplicate",
)
def hydrate_selection(_store_id: dict, listing: dict | None, user_data: dict | None):
    """Show a freshly mounted page the dataset the session already has active.

    Pages are rebuilt on every navigation and the layout cannot read the user
    store, so coming back from the inspector would otherwise show nothing
    selected. The options go out together with the value because the layout
    renders the map list: a spectrum's name set against it would be dropped by
    the dropdown, and `update_selected_dataset` would then clear the store.
    """
    store = UserStore(**(user_data or {}))
    selected = store.selected_dataset
    # a desktop session's listing reaches the store after mount, like this
    listing = session_listing(user_data) or listing
    names = dataset_names(listing or {}, store.spectrum_only)
    if not selected or selected == "none" or selected not in names:
        return no_update, no_update
    return dropdown_options(names), selected


@callback(
    Output(_GRID_ID, "rowData"),
    Output(_GRID_ID, "selectedRows", allow_duplicate=True),
    Output(tableIDs.groups.indexed, "options"),
    Output(tableIDs.types.indexed, "options"),
    Input(_LISTSTORE_ID, "data"),
    Input(_MODE_ID, "value"),
    Input(tableIDs.groups.indexed, "value"),
    Input(tableIDs.types.indexed, "value"),
    Input(tableIDs.located.indexed, "value"),
    Input(_SAMPLEFILTER_ID, "data"),
    State(_DROPDOWN_ID, "value"),
    prevent_initial_call="initial_duplicate",
)
def update_table_rows(
    listing: dict | None,
    spectrum_only: bool | None,
    groups: list[str] | None,
    types: list[str] | None,
    located_only: bool | None,
    samples: list[str] | None,
    selected: str | None,
):
    """Give the grid the rows that pass the controls above it.

    The grid drops its selection when the selected row is filtered out, and
    does not take it back when the row returns, so a change of filter sets the
    selection again if the selected dataset is among the rows. Only a change
    of filter: a new listing or mode clears the selection in a callback of its
    own, and the value read here may be the one from before that.
    """
    rows = table_rows(listing, bool(spectrum_only))
    shown = filter_rows(
        rows,
        groups=groups,
        types=types,
        located_only=bool(located_only),
        samples=samples,
    )
    selected_rows = no_update
    triggered = {
        component_id["type"]
        for component_id in ctx.triggered_prop_ids.values()
        if isinstance(component_id, dict)
    }
    filter_changed = bool(triggered) and triggered <= _FILTER_TYPES
    if filter_changed and any(row["name"] == selected for row in shown):
        selected_rows = {"ids": [selected]}
    return (
        shown,
        selected_rows,
        facet_values(rows, "group_name"),
        facet_values(rows, "sample_type"),
    )


@callback(
    Output(tableIDs.sampledisplay.indexed, "hidden"),
    Output(tableIDs.samplebadge.indexed, "children"),
    Input(_SAMPLEFILTER_ID, "data"),
    Input(_DROPDOWN_ID, "value"),
)
def update_clear_display(samples: list[str] | None, selected: str | None):
    """Show "Clear" while there is something for it to clear: a map filter,
    which the badge beside it names, or an active dataset. Bootstrap hides the
    badge while it is empty."""
    has_selection = bool(selected) and selected != "none"
    return (
        not (samples or has_selection),
        sample_filter_label(samples) if samples else "",
    )


def selected_row_name(selected_rows: list[dict] | dict | None) -> str | None:
    """The dataset a grid's ``selectedRows`` names. The prop is a list of rows
    when the grid reports a selection, and still the ``{"ids": [...]}`` a
    callback set it to until the grid has done so."""
    if not selected_rows:
        return None
    if isinstance(selected_rows, dict):
        ids = selected_rows.get("ids") or []
        return ids[0] if ids else None
    return selected_rows[0].get("name")


@callback(
    Output(_DROPDOWN_ID, "value", allow_duplicate=True),
    Output(_GRID_ID, "selectedRows", allow_duplicate=True),
    Input(_GRID_ID, "selectedRows"),
    Input(_DROPDOWN_ID, "value"),
    prevent_initial_call=True,
)
def sync_table_selection(selected_rows: list[dict] | dict | None, value: str | None):
    """Keep the grid's selected row and the dataset dropdown in step.

    A row picked in the grid becomes the dropdown's value. The other way
    round, whatever else sets or clears the dropdown (a new working directory,
    the mode control, a refresh, a click on the map) moves the grid's
    selection. An emptied grid selection is not carried over: it is what the
    grid reports when a filter hides the selected row, and that should not
    deselect the dataset.
    """
    has_value = bool(value) and value != "none"
    grid_name = selected_row_name(selected_rows)

    if ctx.triggered_id == _GRID_ID:
        if not grid_name or grid_name == value:
            return no_update, no_update
        return grid_name, no_update

    if has_value:
        if grid_name == value:
            return no_update, no_update
        return no_update, {"ids": [value]}
    if grid_name is None:
        return no_update, no_update
    return no_update, []


clientside_callback(
    ClientsideFunction(namespace="dataset_table", function_name="quick_filter"),
    Output(_GRID_ID, "dashGridOptions"),
    Input(tableIDs.search.indexed, "value"),
    State(_GRID_ID, "dashGridOptions"),
)


@callback(
    Output(tableIDs.count.indexed, "children"),
    Input(_GRID_ID, "virtualRowData"),
    Input(_LISTSTORE_ID, "data"),
    Input(_MODE_ID, "value"),
    prevent_initial_call=True,
)
def update_table_count(
    virtual_rows: list[dict] | None,
    listing: dict | None,
    spectrum_only: bool | None,
):
    n_total = len(dataset_names(listing or {}, bool(spectrum_only)))
    n_shown = n_total if virtual_rows is None else len(virtual_rows)
    return count_label(
        min(n_shown, n_total),
        n_total,
        truncated=bool((listing or {}).get("truncated")),
        spectrum_only=bool(spectrum_only),
    )


def _listing_metadata(listing: dict | None) -> dict:
    return (listing or {}).get("sample_metadata") or {}


def _visible_samples(virtual_rows: list[dict] | None) -> set[str] | None:
    if virtual_rows is None:
        return None
    return {row["sample_id"] for row in virtual_rows if row.get("sample_id")}


@callback(
    Output(_MAP_ID, "figure"),
    Input(_LISTSTORE_ID, "data"),
    Input(_MAP_STYLE_ID, "value"),
    Input(_GRID_ID, "virtualRowData"),
    Input(_DROPDOWN_ID, "value"),
    State(_SAMPLEFILTER_ID, "data"),
    Input(_MAP_FOCUS_ID, "data"),
    prevent_initial_call=True,
)
def update_map_figure(
    listing: dict | None,
    map_style: str | None,
    virtual_rows: list[dict] | None,
    selected: str | None,
    sample_filter: list[str] | None,
    focus: dict | None = None,
):
    """The one writer of the map figure, and always a whole figure.

    Everything that decides the figure is an input: the listing's samples, the
    map style, the samples dimmed because the table has no row left for them,
    and the active dataset's sample, which is ringed and centered on. Answering
    some of these with a `Patch` does not work: several inputs change in one
    round (a new listing changes the rows and clears the selection), dash then
    calls this again before the first answer is back and drops that answer, so
    a patch would land on a figure that was never rebuilt. The figure is a few
    kilobytes, and its ``uirevision`` keeps the user's zoom and pan.

    ``focus`` is what the map was last told to show and the number of that
    request: a sample clicked on the map (`filter_table_from_map`) or of a
    dataset made active elsewhere (`focus_map_on_selection`), which the figure
    zooms to and centers on while no dataset is active, or the extent of all
    the samples (`zoom_to_extent`), which holds until another dataset becomes
    active. It outlives the selection, so deselecting leaves the map where it
    is. Plotly lets a figure's zoom or center override the user's only when it
    differs from the previous figure's, so the request number is folded into
    both as an offset too small to see: every request moves the map, and the
    figures in between leave the user's view alone.
    """
    meta = _listing_metadata(listing)
    records = meta.get("records") or []
    active_sample = (meta.get("map_samples") or {}).get(selected) if selected else None
    styling = sample_map.point_styling(
        records, _visible_samples(virtual_rows), active_sample
    )
    style = sample_map._map_styles.get(
        map_style or "Satellite", sample_map._map_styles["Satellite"]
    )

    available = AvailableDatasets(
        available_files=(listing or {}).get("available_files") or [],
        sample_metadata=meta or None,
    )
    try:
        fig = sample_map.get_map(style, available_data=available)
    except (RuntimeError, KeyError, ValueError):
        spectraLogger.exception("Failed to build the sample map")
        return no_update

    sample_map.apply_point_styling(fig, styling)
    focus = focus or {}
    center = zoom = None
    if focus.get("extent"):
        view = sample_map.extent_view(records)
        if view is not None:
            center, zoom = view
            if selected != focus.get("at"):
                center = styling["center"] or center
    elif (
        focus_center := sample_map.sample_location(records, focus.get("sample"))
    ) is not None:
        # at the focused sample whatever the map centers on, so that the zoom
        # stays the same figure to figure until the next request. None when
        # the setting leaves the zoom alone.
        zoom = sample_map.select_zoom(
            records, Settings().map_zoom_on_select_percent, focus_center
        )
        center = styling["center"] or focus_center
    if center is not None:
        # plotly compares latitude and longitude separately
        offset = focus["n"] % 1000
        fig.update_layout(
            map_center={
                "lat": center["lat"] + offset * 1e-9,
                "lon": center["lon"] + offset * 1e-9,
            }
        )
        if zoom is not None:
            fig.update_layout(map_zoom=zoom + offset * 1e-6)
    # a box or lasso outline is the user's, so plotly keeps it across figures
    # until this changes: once the selection has become (or stopped being) the
    # table's filter, the dimmed points are what shows it
    fig.update_layout(selectionrevision="|".join(sample_filter or []))
    return fig


@callback(
    Output(_MAP_FOCUS_ID, "data", allow_duplicate=True),
    Input(_MAP_EXTENT_ID, "n_clicks"),
    State(_MAP_FOCUS_ID, "data"),
    State(_DROPDOWN_ID, "value"),
    prevent_initial_call=True,
)
def zoom_to_extent(n_clicks: int | None, focus: dict | None, selected: str | None):
    """ "Full Dataset": show every sample, whatever dataset is active."""
    if not n_clicks:
        return no_update
    return {"extent": True, "at": selected, "n": (focus or {}).get("n", 0) + 1}


@callback(
    Output(_MAP_FOCUS_ID, "data", allow_duplicate=True),
    Input(_DROPDOWN_ID, "value"),
    State(_LISTSTORE_ID, "data"),
    State(_MAP_FOCUS_ID, "data"),
    prevent_initial_call=True,
)
def focus_map_on_selection(
    selected: str | None, listing: dict | None, focus: dict | None
):
    """A dataset made active by anything but a click on the map (a row of the
    table, the session's dataset on coming back to the page) moves the map as
    that click would.

    The focus names the dataset it was made for in ``at``, which is how the
    click's own selection is told apart here. Deselecting forgets the name and
    nothing else, so the map stays put and selecting the dataset again moves
    it again.
    """
    focus = focus or {}
    if not selected or selected == "none":
        return {**focus, "at": None} if focus.get("at") else no_update
    if focus.get("at") == selected:
        return no_update
    meta = _listing_metadata(listing)
    sample = (meta.get("map_samples") or {}).get(selected)
    if sample_map.sample_location(meta.get("records"), sample) is None:
        return no_update
    return {"sample": sample, "at": selected, "n": focus.get("n", 0) + 1}


@callback(
    Output(_SAMPLEFILTER_ID, "data"),
    Output(_DROPDOWN_ID, "value", allow_duplicate=True),
    Output(_MAP_FOCUS_ID, "data"),
    Input(_MAP_ID, "selectedData"),
    Input(_MAP_ID, "clickData"),
    Input(tableIDs.clearsamples.indexed, "n_clicks"),
    Input(_LISTSTORE_ID, "data"),
    State(_SAMPLEFILTER_ID, "data"),
    State(_MODE_ID, "value"),
    State(_DROPDOWN_ID, "value"),
    State(_MAP_FOCUS_ID, "data"),
    prevent_initial_call=True,
)
def filter_table_from_map(
    selected_data: dict | None,
    click_data: dict | None,
    _n_clear: int | None,
    listing: dict | None,
    current: list[str] | None,
    spectrum_only: bool | None,
    current_value: str | None,
    focus: dict | None = None,
):
    """Samples picked on the map filter the table.

    A box or lasso selection filters to the samples inside it, a click to the
    sample clicked and any drawn on the same spot, of which plotly reports
    only the topmost; emptying the selection on the map, the "Clear" button
    and a new listing all lift the filter. "Clear" deselects the active dataset
    as well, and a click on the map that hits no sample presses it
    (assets/dataset_table.js); neither moves the map. A click on a sample with
    exactly one dataset also selects that dataset, since there is nothing left
    to choose.
    Otherwise picking samples clears a selection that is not a dataset of one
    of them: the map named samples, and the active dataset is of another.

    A click on a sample is also what the map goes to (`update_map_figure`):
    the sample, the dataset the click leaves active and a running count of the
    requests go to the focus store. A new listing empties it.

    Dash only fires on a changed prop and clicking the same point twice yields
    the same `clickData`, so it is cleared once read (a side update, which does
    not re-trigger anything).
    """
    current = current or []
    records = _listing_metadata(listing).get("records") or []
    known = {str(r["sample_id"]) for r in records}
    trigger_props = {t["prop_id"].rpartition(".")[2] for t in ctx.triggered}

    samples: list[str] = []
    new_value = no_update
    new_focus = no_update
    clicked = False
    if "clickData" in trigger_props and click_data:
        set_props(_MAP_ID, {"clickData": None})
        samples = [
            s for s in sample_map.sample_ids_from_points(click_data) if s in known
        ]
        if not samples:
            return no_update, no_update, no_update
        focus_sample = samples[0]
        samples = sample_map.colocated_sample_ids(records, samples)
        clicked = True
    elif "selectedData" in trigger_props:
        picked = sample_map.sample_ids_from_points(selected_data)
        samples = [s for s in picked if s in known]
    elif "n_clicks" in trigger_props and _n_clear:
        if current_value and current_value != "none":
            new_value = None
    elif "data" not in trigger_props:
        return no_update, no_update, no_update
    elif focus:
        new_focus = None

    if samples:
        rows = filter_rows(table_rows(listing, bool(spectrum_only)), samples=samples)
        names = [row["name"] for row in rows]
        if clicked and len(names) == 1:
            if names[0] != current_value:
                new_value = names[0]
        elif current_value and current_value not in names:
            new_value = None
    if clicked:
        new_focus = {
            "sample": focus_sample,
            "at": current_value if new_value is no_update else new_value,
            "n": (focus or {}).get("n", 0) + 1,
        }

    new_filter = no_update if samples == current else samples
    return new_filter, new_value, new_focus
