"""The loading state of a zone of the dashboard (T-521).

A tab switch left the content of the tab before on screen, still, with the new tab already marked in the bar: up to 2 s on Tech
Radar. :func:`loading_zone` wraps a zone a callback redraws — the content of the tab, the results container of a subtab — in a
``dcc.Loading`` that shows the spinner of ``zz_visual_refresh.css`` (``.wt-spinner``) over what the zone holds meanwhile. Only a
callback that writes the ``children`` of the zone itself shows it: the star of a row or the search of another zone does not wake it.
"""

from typing import Any, cast

from dash import dcc, html

# A zone redrawn in less than this shows nothing: a spinner that comes and goes in two frames is a flicker. It leaves the
# spinner under 200 ms after the click with the renderer's own dispatch (26 to 66 ms, measured in a browser) ahead of it.
DELAY_MS = 60


def loading_zone(container: html.Div, pinned: bool = False) -> dcc.Loading:
    """``container`` with the spinner over it while a callback rewrites its ``children``.

    Args:
        container: The element a callback draws into, with its ``id``: ``#tab-content``, or the results container of a subtab.
        pinned: The spinner sits where the window shows it at every scroll instead of at the top of the zone. For a container
            that begins near the bottom edge of a short window, as the results of a subtab do: there their spinner stayed out of
            sight.

    Returns:
        The ``dcc.Loading`` to put where ``container`` went. The container keeps its id, its style and its children.

    Raises:
        ValueError: A container without an id: no callback could be matched to it, and the spinner would never show.
    """
    target = getattr(container, "id", None)  # a component holds the id only when one was given
    if not isinstance(target, str) or not target:
        raise ValueError("loading_zone needs the id of the container a callback draws into")
    return dcc.Loading(
        container,
        parent_className="wt-loading wt-loading-pinned" if pinned else "wt-loading",
        # Dash hides the children while its spinner shows: here the zone keeps what it holds, under the spinner.
        overlay_style={"visibility": "visible"},
        # Dash types the targets as a dictionary without keys: the id of the zone is not a literal, so it goes as Any.
        target_components=cast(Any, {target: "children"}),
        # A screen reader gets the name: the ring alone says nothing. The name is not an identifier, so it goes as a dict.
        custom_spinner=html.Div(className="wt-spinner", role="status", **cast(Any, {"aria-label": "Cargando"})),
        # Not at mount: a zone mounted with nothing to wait for would show the spinner for a frame.
        show_initially=False,
        delay_show=DELAY_MS,
    )
