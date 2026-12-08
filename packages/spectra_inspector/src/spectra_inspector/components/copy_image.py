"""The "copy to clipboard" button of the plots.

``assets/copy_image.js`` does the whole job in the browser; nothing here is
wired to a callback. The script finds a button by ``COPY_BUTTON_CLASS`` and
copies the one graph inside its closest ``COPY_SCOPE_CLASS`` ancestor.

Where the browser has no clipboard (an insecure context) the button is
disabled by the script. The tooltip carries both texts and ``assets/layout.css``
shows the one that applies; the button is only marked ``aria-disabled``,
because a ``disabled`` one gets no mouse events and could not explain itself.
"""

import dash_bootstrap_components as dbc
from dash import html

COPY_BUTTON_CLASS = "si-copy-image"
COPY_SCOPE_CLASS = "si-copy-scope"
COPY_ICON = "fa-regular fa-copy"

UNAVAILABLE_TEXT = "Copying needs the app to be opened over HTTPS or on localhost"


def copy_tooltip_text(text: str) -> list[html.Span]:
    return [
        html.Span(text, className="si-copy-ready"),
        html.Span(UNAVAILABLE_TEXT, className="si-copy-unavailable"),
    ]


def copy_button(component_id: dict) -> dbc.Button:
    """The icon-only button of an image panel's header."""
    return dbc.Button(
        html.I(className=COPY_ICON),
        id=component_id,
        color="secondary",
        className=COPY_BUTTON_CLASS,
    )
