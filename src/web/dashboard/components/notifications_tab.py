"""Fixed Notifications tab implementation with working callbacks."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import dash_bootstrap_components as dbc
from dash import Input, Output, State, callback_context, html

from src.alerts import rules_store
from src.services.watcher_events import WatcherEventsSummary, build_daily_summary
from src.utils.datetime_utils import utc_now
from src.utils.logging import get_logger
from src.web.dashboard.visibility import is_public_request

logger = get_logger(__name__)

# Severity as the producers write it (``rules_store``) and as the dashboard says it; a level
# missing here is shown as written, upper-cased as before.
SEVERITY_ES = {"critical": "Crítica", "high": "Alta", "medium": "Media", "low": "Baja"}

_MONTHS = ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic")


def _format_created(value: Any) -> str:
    """A rule's ``created_at`` as the dashboard writes dates: «25 nov 2026 06:10 UTC».

    The tab stamps naive UTC; the producers stamp an offset. A value that is not an
    ISO date is shown as it comes, and a rule without one reads «sin fecha».
    """
    text = str(value or "").strip()
    if not text:
        return "sin fecha"
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return text
    if moment.tzinfo is not None:
        moment = moment.astimezone(UTC)
    return f"{moment.day} {_MONTHS[moment.month - 1]} {moment.year} {moment:%H:%M} UTC"


# Who keeps an ``auto_managed`` rule in step, by the ``source`` its producer writes
# (see the ``sync_*_rules`` functions in rules_store). The tab names that manager
# on the rule's card; a source missing here reads as managed automatically.
MANAGED_RULE_SOURCES = {
    "price_watch": "Precios",
    "data_freshness": "el vigilante de frescura",
    "stack_cves": "Security",
    "stack_eol": "Tech Radar",
}

# The rules whose producer is the private tab «Precios» (T-251): they name what the user watches and what
# it costs. The public hostname lists the other rules; the store is the same and nothing is deleted.
PRIVATE_RULE_SOURCES = frozenset({"price_watch"})


def visible_rules(rules: list[Any]) -> list[Any]:
    """The rules this request may see: under the public hostname those of the private tabs stay out (T-251)."""
    if not is_public_request():
        return rules
    return [rule for rule in rules if not (isinstance(rule, dict) and rule.get("source") in PRIVATE_RULE_SOURCES)]


def _get_rule_id(rule: Any) -> str:
    """Extract a rule ID from rule objects, dicts, or bare ID values.

    Args:
        rule: A rule object with an ``id`` attribute, a rule dict with an ``id``
            key, or a bare rule-ID value.

    Returns:
        The rule ID as a string (empty string when none is available).
    """
    if hasattr(rule, "id"):
        return str(rule.id)
    if isinstance(rule, dict):
        return str(rule.get("id", ""))
    return str(rule)


class NotificationsManager:
    """Manager for alert rules, delegating to the shared :mod:`src.alerts.rules_store`.

    The store is the one every producer writes, ``rules_store.default_rules_file()``
    under the project root, so the tab shows the rules the ETLs and the watchers
    write wherever the dashboard was started from (T-255). Nothing is created
    until a rule is written: the store makes its folder then.
    """

    def __init__(self):
        self.rules_file = rules_store.default_rules_file()

    def load_rules(self) -> list[dict[str, Any]]:
        """Load all alert rules from the shared store (empty when absent)."""
        return rules_store.load_rules(self.rules_file)

    def save_rule(self, rule: dict[str, Any]) -> bool:
        """Insert or update a rule by id via the shared store.

        Args:
            rule: Rule dictionary; an existing rule with the same ``id`` is
                replaced, otherwise the rule is appended.

        Returns:
            ``True`` on success (including a no-op unchanged payload),
            ``False`` if the write failed.
        """
        try:
            rules_store.upsert_rule(rule, rules_file=self.rules_file)
            return True
        except OSError:
            return False

    def delete_rule(self, rule_id: str) -> bool:
        """Remove a rule by id from the shared store.

        Args:
            rule_id: ID of the rule to remove.

        Returns:
            ``True`` if the rule was present and removed, ``False`` otherwise.
        """
        try:
            return rules_store.resolve_rule(rule_id, rules_file=self.rules_file)
        except OSError:
            return False


def render_notifications_tab() -> dbc.Container:
    """Render the main notifications tab content."""
    return dbc.Container(
        [
            # Header
            dbc.Row(
                [
                    dbc.Col(
                        [
                            html.H3("🔔 Reglas de alerta", className="mb-3"),
                            html.P(
                                "Crea y gestiona reglas de alerta para recibir avisos del contenido que importa.",
                                className="text-muted mb-4",
                            ),
                        ],
                        width=12,
                    ),
                ]
            ),
            # Daily resumen (T-083): last-24h watcher events, above the rules.
            dbc.Row(
                [
                    dbc.Col(
                        [
                            dbc.Card(
                                [
                                    dbc.CardHeader(
                                        dbc.Row(
                                            [
                                                dbc.Col(
                                                    html.H5("📅 Últimas 24 h", className="mb-0"),
                                                    width="auto",
                                                ),
                                                dbc.Col(
                                                    dbc.Button(
                                                        "Actualizar",
                                                        id="daily-summary-refresh-btn",
                                                        color="secondary",
                                                        outline=True,
                                                        size="sm",
                                                        n_clicks=0,
                                                    ),
                                                    width="auto",
                                                    className="ms-auto",
                                                ),
                                            ],
                                            align="center",
                                            justify="between",
                                        )
                                    ),
                                    # Both sections are drawn here, not by a callback firing on mount: that asked for the same page
                                    # once more, one request per opening (T-330).
                                    dbc.CardBody(html.Div(id="daily-summary-container", children=daily_summary_content())),
                                ],
                                className="mb-4",
                            ),
                        ],
                        width=12,
                    ),
                ]
            ),
            # Action buttons
            dbc.Row(
                [
                    dbc.Col(
                        [
                            dbc.Button(
                                "Crear regla de alerta",
                                id="create-rule-btn",
                                color="primary",
                                className="me-2",
                                n_clicks=0,
                            ),
                            dbc.Button(
                                "Actualizar reglas",
                                id="reload-rules-btn",
                                color="secondary",
                                outline=True,
                                n_clicks=0,
                            ),
                        ],
                        width=12,
                    ),
                ],
                className="mb-4",
            ),
            # Rules list
            dbc.Row(
                [
                    dbc.Col(
                        [
                            html.Div(id="rules-list-container", children=rules_list_content()),
                        ],
                        width=12,
                    ),
                ]
            ),
            # Status message
            dbc.Row(
                [
                    dbc.Col(
                        [
                            html.Div(id="rule-save-status"),
                        ],
                        width=12,
                    ),
                ]
            ),
            # Rule creation modal
            dbc.Modal(
                [
                    dbc.ModalHeader(dbc.ModalTitle("Crear regla de alerta"), id="rule-modal-header"),
                    dbc.ModalBody(id="rule-modal-body"),
                    dbc.ModalFooter(
                        [
                            dbc.Button(
                                "Cancelar",
                                id="rule-modal-cancel",
                                color="secondary",
                                className="me-2",
                            ),
                            dbc.Button("Guardar regla", id="rule-modal-save", color="primary"),
                        ]
                    ),
                ],
                id="rule-modal",
                is_open=False,
                size="lg",
            ),
        ],
        fluid=True,
    )


def render_rules_list(rules: list[Any]) -> dbc.Container:
    """Render the list of alert rules."""
    if not rules:
        return dbc.Container(
            [
                dbc.Alert(
                    "Todavía no hay reglas de alerta. Pulsa «Crear regla de alerta» para crear la primera.",
                    color="info",
                    className="mt-3",
                ),
            ],
            fluid=True,
        )

    rules_cards = []
    for rule in rules:
        rule_id = rule.get("id", "unknown")
        rule_name = rule.get("name", "Regla sin nombre")
        rule_description = rule.get("description", "")
        is_active = rule.get("active", True)
        created_at = rule.get("created_at", "")

        status_badge = dbc.Badge(
            "Activa" if is_active else "Desactivada",
            color="success" if is_active else "secondary",
            className="me-2",
        )

        # Watcher-managed rules (e.g. data freshness) carry a severity.
        severity = str(rule.get("severity", "")).lower()
        if severity:
            status_badges = [
                status_badge,
                dbc.Badge(SEVERITY_ES.get(severity, severity.upper()), color="danger" if severity == "high" else "warning", className="ms-1"),
            ]
        else:
            status_badges = [status_badge]

        # A producer keeps a managed rule in step on every cycle (sync_price_rules and
        # its siblings in rules_store recreate it), so deleting or disabling it here
        # would be undone minutes later: the card offers neither button and names
        # its manager instead (T-256).
        is_managed = rule.get("auto_managed") is True
        if is_managed:
            manager = MANAGED_RULE_SOURCES.get(str(rule.get("source", "")))
            status_badges.append(
                dbc.Badge(
                    f"Gestionada por {manager}" if manager else "Gestionada automáticamente",
                    color="info",
                    className="ms-1",
                    title="Otra parte de Watchtower mantiene esta regla y la recrea en cada ciclo: eliminarla o desactivarla desde aquí no tendría efecto.",
                )
            )

        actions: list[Any] = []
        if not is_managed:
            actions = [
                dbc.ButtonGroup(
                    [
                        dbc.Button(
                            "Eliminar",
                            id=f"delete-rule-{rule_id}",
                            color="danger",
                            outline=True,
                            size="sm",
                            n_clicks=0,
                        ),
                        dbc.Button(
                            "Activar" if not is_active else "Desactivar",
                            id=f"toggle-rule-{rule_id}",
                            color="success" if not is_active else "warning",
                            outline=True,
                            size="sm",
                            n_clicks=0,
                        ),
                    ],
                    className="mt-3",
                ),
            ]

        card = dbc.Card(
            [
                dbc.CardBody(
                    [
                        dbc.Row(
                            [
                                dbc.Col(
                                    [
                                        html.H5(rule_name, className="mb-2"),
                                        html.P(
                                            rule_description or "Sin descripción",
                                            className="text-muted mb-3",
                                        ),
                                    ],
                                    width=8,
                                ),
                                dbc.Col(
                                    [
                                        *status_badges,
                                    ],
                                    width=4,
                                    className="text-end",
                                ),
                            ]
                        ),
                        html.Div(
                            [
                                html.Small(
                                    [
                                        html.Strong("Creada: "),
                                        _format_created(created_at),
                                    ],
                                    className="text-muted",
                                ),
                            ],
                            className="mb-3",
                        ),
                        *actions,
                    ]
                ),
            ],
            className="mb-3",
        )

        rules_cards.append(card)

    return dbc.Container(rules_cards, fluid=True)


def render_rule_form() -> dbc.Container:
    """Render the rule creation/editing form."""
    return dbc.Container(
        [
            html.H4("Datos de la regla", className="mb-4"),
            dbc.Row(
                [
                    dbc.Col(
                        [
                            dbc.Label("Nombre de la regla *"),
                            dbc.Input(
                                id="rule-name-input",
                                placeholder="Escribe el nombre de la regla",
                                type="text",
                                className="mb-3",
                            ),
                        ],
                        width=12,
                    ),
                ]
            ),
            dbc.Row(
                [
                    dbc.Col(
                        [
                            dbc.Label("Descripción"),
                            dbc.Textarea(
                                id="rule-description-input",
                                placeholder="Describe qué vigila esta regla",
                                className="mb-3",
                                rows=3,
                            ),
                        ],
                        width=12,
                    ),
                ]
            ),
            dbc.Row(
                [
                    dbc.Col(
                        [
                            dbc.Checklist(
                                id="rule-is-active",
                                options=[
                                    {"label": "Activar esta regla", "value": True},
                                ],
                                value=[True],
                                className="mb-3",
                            ),
                        ],
                        width=12,
                    ),
                ]
            ),
            html.Hr(),
            html.H5("Configuración básica", className="mb-3"),
            html.P(
                "Este formulario es una versión simplificada. La versión completa incluirá editores de condiciones, canales de notificación y horarios de silencio.",
                className="text-muted mb-3",
            ),
        ],
        fluid=True,
    )


def render_daily_summary_section(summary: WatcherEventsSummary) -> html.Div:
    """Render the last-24h watcher-events resumen.

    Shows a headline with the total, one row per ``(watcher, event_type)``
    group (watcher badge, type badge, sample message from the latest event,
    count and relative timestamp) and a per-watcher breakdown footer. A calm
    muted note replaces everything when the window is empty.

    Args:
        summary: Precompiled summary from ``build_daily_summary``.

    Returns:
        Dash layout for the ``daily-summary-container`` body.
    """
    if summary.total == 0:
        return html.Div(
            html.P(
                f"Sin eventos en las últimas {summary.window_hours} h. Los vigilantes publicarán aquí sus cambios.",
                className="text-muted mb-0",
            )
        )

    plural = "s" if summary.total != 1 else ""
    headline = html.P(
        [
            html.Strong(str(summary.total)),
            f" evento{plural} en las últimas {summary.window_hours} h",
        ],
        className="mb-3",
    )

    rows: list[dbc.ListGroupItem] = []
    for group in summary.groups:
        rows.append(
            dbc.ListGroupItem(
                dbc.Row(
                    [
                        dbc.Col(
                            [
                                dbc.Badge(group.watcher, color="info", pill=True, className="me-2"),
                                dbc.Badge(group.event_type, color="secondary", pill=True),
                                html.Span(group.message, className="d-block mt-1"),
                            ],
                            width=12,
                            lg=8,
                        ),
                        dbc.Col(
                            [
                                dbc.Badge(f"×{group.count}", color="primary", pill=True),
                                html.Small(group.latest_relative, className="text-muted ms-2"),
                            ],
                            width=12,
                            lg=4,
                            className="text-lg-end mt-2 mt-lg-0",
                        ),
                    ],
                    align="start",
                )
            )
        )

    breakdown = " · ".join(f"{watcher}: {count}" for watcher, count in summary.per_watcher.items())
    footer = html.Small(f"Por vigilante: {breakdown}", className="text-muted")

    return html.Div([headline, dbc.ListGroup(rows, className="mb-2"), footer])


def rules_list_content() -> Any:
    """The list of alert rules as the tab shows it.

    The tab draws it when it is rendered, and the buttons above it ask for it again (T-330). A store
    that cannot be read is said on the tab and left in the log: the page still renders.
    """
    try:
        manager = NotificationsManager()
        return render_rules_list(visible_rules(manager.load_rules()))
    except Exception as e:
        logger.error("The list of alert rules could not be read: %s", e)
        return dbc.Alert(f"Error al cargar las reglas: {e!s}", color="danger", dismissable=True, className="mb-0")


def daily_summary_content() -> Any:
    """The last-24h watcher-events resumen as the tab shows it.

    The tab draws it when it is rendered, and «Actualizar» scans the event files again (T-330). A
    resumen that cannot be built is said on the tab and left in the log: the page still renders.
    """
    try:
        return render_daily_summary_section(build_daily_summary())
    except Exception as e:
        logger.error("The daily resumen could not be built: %s", e)
        return dbc.Alert(f"Error al cargar el resumen diario: {e!s}", color="danger", dismissable=True, className="mb-0")


def register_notifications_callbacks(app):
    """Register all callbacks for the notifications tab."""

    @app.callback(
        Output("rules-list-container", "children"),
        [
            Input("reload-rules-btn", "n_clicks"),
            Input("create-rule-btn", "n_clicks"),
            Input("rule-modal-save", "n_clicks"),
            Input("rule-modal-cancel", "n_clicks"),
        ],
        # The tab draws the list itself when it is rendered (``rules_list_content``); a fire on mount
        # asked for the same list once more, one request per opening (T-330).
        prevent_initial_call=True,
    )
    def update_rules_list(reload_clicks, create_clicks, save_clicks, cancel_clicks):
        """Draw the list again after a click of the buttons above it."""
        return rules_list_content()

    @app.callback(
        Output("rule-modal", "is_open"),
        [Input("create-rule-btn", "n_clicks"), Input("rule-modal-cancel", "n_clicks"), Input("rule-modal-save", "n_clicks")],
        prevent_initial_call=True,
    )
    def toggle_rule_modal(create_clicks, cancel_clicks, save_clicks):
        """Open the rule modal from its button, and close it from «Cancelar» and «Guardar regla» (T-340).

        Neither button closed it before: the message of a save is under the list of rules, behind the modal.
        """
        ctx = callback_context
        if not ctx.triggered:
            return False
        return ctx.triggered[0]["prop_id"].split(".")[0] == "create-rule-btn"

    @app.callback(
        Output("rule-modal-header", "children"),
        [Input("create-rule-btn", "n_clicks")],
        prevent_initial_call=True,
    )
    def update_modal_header(create_clicks):
        """Update modal header."""
        return dbc.ModalTitle("Crear regla de alerta")

    @app.callback(
        Output("rule-modal-body", "children"),
        [Input("rule-modal", "is_open")],
        # The modal is inserted closed: a fire on mount drew an empty body once per opening (T-290).
        prevent_initial_call=True,
    )
    def update_modal_body(is_open):
        """Update modal body content."""
        if not is_open:
            return ""
        return render_rule_form()

    @app.callback(
        Output("rule-save-status", "children"),
        [Input("rule-modal-save", "n_clicks")],
        [
            State("rule-name-input", "value"),
            State("rule-description-input", "value"),
            State("rule-is-active", "value"),
        ],
        prevent_initial_call=True,
    )
    def save_rule(n_clicks, name, description, is_active):
        """Save rule from modal form."""
        if n_clicks == 0:
            return ""

        try:
            manager = NotificationsManager()

            new_rule = {
                "id": f"rule_{int(utc_now().timestamp())}",
                "name": name or "Nueva regla de alerta",
                "description": description or "",
                "active": bool(is_active and is_active),
                "created_at": utc_now().isoformat(),
                "updated_at": utc_now().isoformat(),
                "conditions": [],
                "notification_channels": [{"type": "browser", "value": True}],
            }

            if manager.save_rule(new_rule):
                return dbc.Alert(
                    "Regla guardada correctamente.",
                    color="success",
                    dismissable=True,
                    duration=3000,
                    className="mt-3",
                )
            else:
                return dbc.Alert(
                    "Error al guardar la regla",
                    color="danger",
                    dismissable=True,
                    duration=5000,
                    className="mt-3",
                )
        except Exception as e:
            return dbc.Alert(
                f"Error al guardar la regla: {e!s}",
                color="danger",
                dismissable=True,
                duration=5000,
                className="mt-3",
            )

    @app.callback(
        Output("daily-summary-container", "children"),
        [Input("daily-summary-refresh-btn", "n_clicks")],
        # The tab draws the resumen itself when it is rendered (``daily_summary_content``); only a
        # click of «Actualizar» scans the event files again (T-330).
        prevent_initial_call=True,
    )
    def update_daily_summary(refresh_clicks):
        """Draw the last-24h watcher-events resumen again after a click of «Actualizar»."""
        return daily_summary_content()
