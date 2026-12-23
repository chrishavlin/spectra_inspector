"""The sample panel: the active dataset's sample, shown as its images (slab
photo, BSE and CL mosaics), or as the list of its maps when it has none.

The image shown opens larger in a dialog. Every element is in the layout from
the start and shown or hidden by the data selection page's callbacks. The
browser only talks to the frontend, so an image reaches it as a data URI, one
at a time, when it is picked.
"""

from collections import Counter
from pathlib import PurePosixPath

import dash_bootstrap_components as dbc
from dash import dcc, html

from spectra_inspector.components.layout_ids import ID, indexedLayoutIDMapper


class samplePanelLayoutIDs(indexedLayoutIDMapper, base="sample-panel"):
    # {"sample", "key", "images"} of what the panel shows, None for nothing
    store = ID()
    images = ID()
    switcherblock = ID()
    switcher = ID()
    open = ID()
    image = ID()
    caption = ID()
    modal = ID()
    modaltitle = ID()
    modalimage = ID()
    maps = ID()


def image_options(images: list[dict]) -> list[dict]:
    """The switcher's options: the file name without its extension, or the
    whole path where two images would otherwise read the same."""
    stems = Counter(PurePosixPath(image["name"]).stem for image in images)
    options = []
    for image in images:
        stem = PurePosixPath(image["name"]).stem
        label = stem if stems[stem] == 1 else image["path"]
        options.append({"label": label, "value": image["path"]})
    return options


def image_caption(image: dict) -> str:
    return f"{image['name']} · {image['width']} x {image['height']} px"


def sample_map_names(listing: dict | None, sample: str) -> list[str]:
    listing = listing or {}
    map_samples = (listing.get("sample_metadata") or {}).get("map_samples") or {}
    return [
        name
        for name in listing.get("available_files") or []
        if map_samples.get(name) == sample
    ]


def map_list(sample: str, names: list[str], note: str | None = None) -> list:
    """What the panel shows for a sample without images; ``note`` says why
    when that is not for want of any."""
    children: list = []
    if note:
        children.append(html.Div(note, className="text-danger"))
    if names:
        children.append(html.Div(f"Maps of sample {sample}", className="fw-bold"))
        children.append(html.Ul([html.Li(name) for name in names]))
    else:
        children.append(
            html.Div(f"No maps of sample {sample}.", className="text-muted")
        )
    return children


def sample_panel(component_index: int = 0) -> html.Div:
    ids = samplePanelLayoutIDs(index=component_index)

    switcher = dbc.RadioItems(
        id=ids.switcher.indexed,
        options=[],
        value=None,
        className="btn-group flex-wrap si-button-radio",
        inputClassName="btn-check",
        labelClassName="btn btn-outline-secondary btn-sm",
        labelCheckedClassName="active",
    )
    image = html.Button(
        html.Img(id=ids.image.indexed, alt="Sample image"),
        id=ids.open.indexed,
        title="Show larger",
        className="btn p-0 si-sample-image",
    )
    modal = dbc.Modal(
        [
            dbc.ModalHeader(dbc.ModalTitle(id=ids.modaltitle.indexed)),
            dbc.ModalBody(
                html.Img(
                    id=ids.modalimage.indexed,
                    alt="Sample image",
                    className="si-sample-image-large",
                )
            ),
        ],
        id=ids.modal.indexed,
        is_open=False,
        size="xl",
        centered=True,
    )

    return html.Div(
        [
            dcc.Store(id=ids.store.indexed),
            html.Div(
                [
                    html.Div(switcher, id=ids.switcherblock.indexed, hidden=True),
                    dcc.Loading(
                        [
                            image,
                            html.Div(
                                id=ids.caption.indexed, className="small text-muted"
                            ),
                        ],
                        delay_show=300,
                    ),
                ],
                id=ids.images.indexed,
                hidden=True,
            ),
            html.Div(id=ids.maps.indexed),
            modal,
        ],
        id=ids.div.indexed,
        className="mb-3",
        hidden=True,
    )
