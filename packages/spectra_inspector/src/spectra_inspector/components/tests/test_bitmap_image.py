import dash_bootstrap_components as dbc
from matplotlib import colormaps

from spectra_inspector.components.bitmap_image import bitmap_image_layout
from spectra_inspector.components.copy_image import (
    COPY_BUTTON_CLASS,
    COPY_SCOPE_CLASS,
)
from spectra_inspector.components.tooltip import hover_tooltip_id
from spectra_inspector.utilities.coerce import get_sequential_colorscales


def test_bitmap_image_layout():

    _, div_ids = bitmap_image_layout(0)
    for prop in div_ids.prop_names:
        assert prop in getattr(div_ids, prop)
        assert getattr(div_ids, prop).indexed["index"] == 0


def test_panel_tooltips_follow_the_mouse_only():
    """A focus-triggered tooltip outlives the mouse: the element dropdown hands
    focus back to its button after a pick and the tooltip stays until a blur."""
    card, _ = bitmap_image_layout(0)
    tooltips = [c for c in card._traverse() if isinstance(c, dbc.Tooltip)]
    assert len(tooltips) == 6
    assert {t.trigger for t in tooltips} == {"hover"}


def test_panel_has_a_copy_button_with_a_tooltip():
    card, ids = bitmap_image_layout(0)
    components = list(card._traverse())
    (button,) = [c for c in components if getattr(c, "id", None) == ids.copy.indexed]
    assert button.className == COPY_BUTTON_CLASS
    assert card.className == COPY_SCOPE_CLASS
    tooltip_id = hover_tooltip_id(ids.copy.indexed)
    assert any(getattr(c, "id", None) == tooltip_id for c in components)


def test_get_sequential_colorscales_restrict_to_common():
    restricted = get_sequential_colorscales(restrict_to_common=True)

    assert restricted
    assert {name.lower() for name in restricted}.issubset(
        {name.lower() for name in colormaps}
    )
