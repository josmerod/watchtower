"""The icons of the dashboard (T-167).

The dashboard loads no icon font, and the ``fas fa-*`` classes of its files painted nothing: the caret of
"Estado del sistema", the GitHub link of an ArXiv paper, the signs of the empty states. :func:`icon` draws one
instead: a span that ``assets/css/icons.css`` turns into an SVG drawing, in the colour of its text and one em
tall, so it follows the size of the element like the ``<i>`` it replaces. (Dash 4.1 has no ``html.Svg`` and no
inner-HTML prop on its elements, which is why the drawing lives in the stylesheet, as a mask.) The drawings
are Lucide's, under the ISC License; the notice is at the top of that sheet.

Use a star (``★``/``☆``) or an emoji as before: this is for the line icons only.
"""

from typing import Any, cast

from dash import html

# The names ``assets/css/icons.css`` draws (``.wt-icon-<name>``).
ICONS = frozenset(
    {
        "bug",
        "chart-line",
        "chevron-right",
        "circle-check",
        "database",
        "github",
        "graduation-cap",
        "hand-heart",
        "satellite-dish",
        "shield",
        "sprout",
        "video",
        "video-off",
        "wallet",
        "zap",
    }
)


def icon(name: str, className: str = "", **kwargs: Any) -> html.Span:
    """One icon by name: one em tall, in the colour of its text.

    Args:
        name: One of :data:`ICONS`.
        className: Classes of the element, after ``wt-icon wt-icon-<name>``: margins and colours (``me-2
            text-primary``).
        **kwargs: Any other prop of the element (``id``, ``style``).

    Raises:
        ValueError: A name the stylesheet does not draw.
    """
    if name not in ICONS:
        raise ValueError(f"unknown icon {name!r}: one of {sorted(ICONS)}")
    return html.Span(
        className=f"wt-icon wt-icon-{name}{(' ' + className) if className else ''}",
        # A decoration: nothing for a screen reader to stop on. The name is not an identifier, so it goes as a dict.
        **cast(Any, {"aria-hidden": "true"}),
        **kwargs,
    )
