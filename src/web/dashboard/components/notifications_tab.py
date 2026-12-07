"""Fixed Notifications tab implementation with working callbacks."""

from __future__ import annotations

from typing import Any

import dash
import dash_bootstrap_components as dbc
from dash import ALL, Input, Output, State, callback_context, dcc, html
from dash.exceptions import PreventUpdate

from src.alerts import rules_store
from src.exceptions.base import error_text
from src.services.watcher_events import WatcherEventsSummary, build_daily_summary
from src.utils.datetime_utils import read_stamp, utc_now, utc_stamp
from src.utils.logging import get_logger
from src.web.dashboard.visibility import is_public_request

logger = get_logger(__name__)

# Severity as the producers write it (``rules_store``) and as the dashboard says it; a level
# missing here is shown as written, upper-cased as before.
SEVERITY_ES = {"critical": "Crítica", "high": "Alta", "medium": "Media", "low": "Baja"}

_MONTHS = ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic")


def _format_created(value: Any) -> str:
    """A rule's ``created_at`` as the dashboard writes dates: «25 nov 2026 06:10 UTC».

    A stamp that carries another offset is converted, and one without its zone is
    UTC: ``read_stamp()`` answers the instant there whichever way it is said
    (T-428), and the line prints that clock. A value that is not an ISO date is
    shown as it comes, and a rule without one reads «sin fecha».
    """
    text = str(value or "").strip()
    if not text:
        return "sin fecha"
    try:
        moment = read_stamp(text)
    except ValueError:
        return text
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

# The buttons of a rule's card carry a pattern id (T-285): the action and the rule it names. «Eliminar» sits
# inside a confirmation dialog whose own id carries the rule alone: a cancellation never reaches the server.
RULE_ACTION_TYPE = "rule-action"
RULE_CONFIRM_TYPE = "rule-confirm"

# What the public page says in place of the introduction: it lists the rules and changes none (T-285).
INTRO_PUBLIC = "Las reglas de alerta de Watchtower, en solo lectura: en la página pública no se crean ni se cambian."

# What the tab says of a store it cannot read or write (T-386): sentences of its own, the same under every hostname.
# The type of the error goes to the log; its text never reaches the page.
STORE_UNREADABLE = "El almacén de reglas de alerta no se puede leer ahora mismo: no se puede abrir o no contiene una lista de reglas. No se ha cambiado nada. El tipo del error está en el registro del panel."
RULE_NOT_CHANGED = "No se pudo cambiar la regla: el almacén de reglas de alerta no se puede leer ni escribir ahora mismo. No se ha cambiado nada."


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

    A store that cannot be read or written is the store's error, ``rules_store.RulesStoreError``, and it
    goes up as it came: the tab catches it where it draws its message (T-386), so that a store that cannot be
    read never reads as an empty one, nor a rule that was not changed as one that was.
    """

    def __init__(self):
        self.rules_file = rules_store.default_rules_file()

    def load_rules(self) -> list[dict[str, Any]]:
        """Load all alert rules from the shared store (empty when absent).

        Raises:
            rules_store.RulesStoreError: The store exists and cannot be read, or is not a list of rules.
        """
        return rules_store.load_rules(self.rules_file)

    def save_rule(self, rule: dict[str, Any]) -> bool:
        """Insert or update a rule by id via the shared store.

        Args:
            rule: Rule dictionary; an existing rule with the same ``id`` is
                replaced, otherwise the rule is appended.

        Returns:
            ``True``: the rule reached the disk (also when it changed nothing).

        Raises:
            rules_store.RulesStoreError: The store cannot be read or written. Nothing was changed.
        """
        rules_store.upsert_rule(rule, rules_file=self.rules_file)
        return True

    def delete_rule(self, rule_id: str) -> bool:
        """Remove a rule by id from the shared store.

        Args:
            rule_id: ID of the rule to remove.

        Returns:
            ``True`` if the rule was present and removed, ``False`` if it was not there.

        Raises:
            rules_store.RulesStoreError: The store cannot be read or written. Nothing was changed.
        """
        return rules_store.resolve_rule(rule_id, rules_file=self.rules_file)

    def set_active(self, rule_id: str, active: bool) -> bool:
        """Deactivate or reactivate a rule made by hand; ``False`` if it is absent.

        Raises:
            rules_store.RulesStoreError: The store cannot be read or written. Nothing was changed.
        """
        return rules_store.set_rule_active(rule_id, active, rules_file=self.rules_file)

    def set_paused(self, rule_id: str, paused: bool = True) -> bool:
        """Pause or resume a managed rule (T-291); ``False`` if it is absent.

        Raises:
            rules_store.RulesStoreError: The store cannot be read or written. Nothing was changed.
        """
        return rules_store.pause_rule(rule_id, paused, rules_file=self.rules_file)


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
                                INTRO_PUBLIC if is_public_request() else "Crea y gestiona reglas de alerta para recibir avisos del contenido que importa.",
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
                            # Hidden under the public hostname (T-285), not dropped: the callbacks that list it as an Input
                            # would fall silent for «Actualizar reglas» too.
                            dbc.Button(
                                "Crear regla de alerta",
                                id="create-rule-btn",
                                color="primary",
                                className="me-2",
                                n_clicks=0,
                                **({"style": {"display": "none"}} if is_public_request() else {}),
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
    """Render the list of alert rules; the paused ones go last, under a muted heading (T-291)."""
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

    paused = [rule for rule in rules if isinstance(rule, dict) and rule.get("paused")]
    rules_cards = [_rule_card(rule) for rule in rules if not (isinstance(rule, dict) and rule.get("paused"))]
    if paused:
        rules_cards += [html.Hr(className="mt-4"), html.H6("En pausa", className="text-muted mb-3"), *(_rule_card(rule) for rule in paused)]
    return dbc.Container(rules_cards, fluid=True)


def _rule_card(rule: Any) -> dbc.Card:
    """One rule's card: its state, who manages it, and the buttons that apply to it (T-285)."""
    rule_id = rule.get("id", "unknown")
    rule_name = rule.get("name", "Regla sin nombre")
    rule_description = rule.get("description", "")
    is_active = rule.get("active", True)
    created_at = rule.get("created_at", "")

    is_paused = bool(rule.get("paused"))
    status_badge = dbc.Badge(
        "Pausada" if is_paused else "Activa" if is_active else "Desactivada",
        color="secondary" if is_paused or not is_active else "success",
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

    # A producer keeps a managed rule in step on every cycle (sync_price_rules and its siblings in
    # rules_store recreate it), so deleting or disabling it here would be undone minutes later: the card
    # names its manager and offers «Pausar», the one thing every producer respects (T-256, T-291).
    is_managed = rule.get("auto_managed") is True
    if is_managed:
        manager = MANAGED_RULE_SOURCES.get(str(rule.get("source", "")))
        status_badges.append(
            dbc.Badge(
                f"Gestionada por {manager}" if manager else "Gestionada automáticamente",
                color="info",
                className="ms-1",
                title="Otra parte de Watchtower mantiene esta regla en cada ciclo: eliminarla o desactivarla desde aquí no tendría efecto. En pausa la deja tranquila hasta que la reanudes o deje de aplicarse.",
            )
        )

    # The public page lists the rules and changes none of them (T-285): it draws no button.
    actions: list[Any] = []
    if not is_public_request():
        if is_managed:
            actions = [_rule_button("Reanudar" if is_paused else "Pausar", "resume" if is_paused else "pause", rule_id, "success" if is_paused else "secondary")]
        else:
            actions = [
                html.Div(
                    [
                        dcc.ConfirmDialogProvider(
                            id={"type": RULE_CONFIRM_TYPE, "rule": str(rule_id)},
                            message=f"¿Eliminar la regla «{rule_name}»? No se puede deshacer.",
                            children=_rule_button("Eliminar", "delete", rule_id, "danger"),
                        ),
                        _rule_button("Activar" if not is_active else "Desactivar", "toggle", rule_id, "success" if not is_active else "warning"),
                    ],
                    className="mt-3 d-flex gap-2 flex-wrap",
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
        className="mb-3 opacity-75" if is_paused else "mb-3",
    )

    return card


def _rule_button(label: str, action: str, rule_id: Any, color: str) -> dbc.Button:
    """A card's button, named by its action and by its rule: the list's callback reads both (pattern ids, T-285)."""
    return dbc.Button(label, id={"type": RULE_ACTION_TYPE, "action": action, "rule": str(rule_id)}, color=color, outline=True, size="sm", n_clicks=0)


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
    that cannot be read is an error state of the tab (T-386): a sentence of the tab's own, never the
    text of the error and never the empty list that would read as «no rules». The log keeps the type
    of the error. The page still renders.
    """
    try:
        manager = NotificationsManager()
        return render_rules_list(visible_rules(manager.load_rules()))
    except rules_store.RulesStoreError as exc:
        logger.error("The list of alert rules could not be read (%s)", type(exc).__name__)  # the type alone: it is what the log keeps of the failure
        return dbc.Alert(STORE_UNREADABLE, color="danger", dismissable=True, className="mb-0")
    except Exception as e:
        logger.error("The list of alert rules could not be read: %s", error_text(e))
        return dbc.Alert(f"Error al cargar las reglas: {type(e).__name__}", color="danger", dismissable=True, className="mb-0")


def daily_summary_content() -> Any:
    """The last-24h watcher-events resumen as the tab shows it.

    The tab draws it when it is rendered, and «Actualizar» scans the event files again (T-330). A
    resumen that cannot be built is said on the tab and left in the log: the page still renders.
    """
    try:
        return render_daily_summary_section(build_daily_summary())
    except Exception as e:
        logger.error("The daily resumen could not be built: %s", error_text(e))
        return dbc.Alert(f"Error al cargar el resumen diario: {error_text(e)}", color="danger", dismissable=True, className="mb-0")


def _clicked_action() -> dict[str, Any] | None:
    """The pattern id of the rule button that was clicked, or of the dialog that was confirmed.

    ``None`` when no card's button did: a click above the list, on a button with a plain id. The call Dash
    makes when it shows the callback its freshly inserted buttons, each without a count, is not a click:
    it is refused there and then, as ``only_inserted`` does for the other tabs (T-162). «Eliminar» never
    counts a click of its own: the dialog around it answers with ``submit_n_clicks`` when it is accepted,
    and with nothing when it is dismissed.
    """
    ids = dash.ctx.triggered_prop_ids
    cards = [entry for entry in dash.ctx.triggered if isinstance(ids.get(str(entry.get("prop_id", ""))), dict)]  # a card's button has a pattern id
    clicked = next((entry for entry in cards if isinstance(entry.get("value"), int) and not isinstance(entry["value"], bool) and entry["value"] >= 1), None)
    if clicked is None:
        if cards and all(entry.get("value") is None for entry in cards):
            raise PreventUpdate
        return None
    return ids[str(clicked["prop_id"])]


def _note(text: str, ok: bool = True) -> dbc.Alert:
    """What became of an action, under the buttons of the tab."""
    return dbc.Alert(text, color="success" if ok else "warning", dismissable=True, duration=3000, className="mt-3")


def _act_on_rule(ident: dict[str, Any]) -> dbc.Alert:
    """Delete, deactivate, pause or resume the rule a card's button named, and say what became of it (T-285, T-291)."""
    if is_public_request():  # the public page lists the rules and changes none of them
        raise PreventUpdate
    rule_id = str(ident.get("rule") or "")
    manager = NotificationsManager()
    action = ident.get("action")
    try:
        if action is None:  # «Eliminar» confirmed
            return _note("Regla eliminada." if manager.delete_rule(rule_id) else "La regla ya no estaba.")
        if action == "toggle":
            rule = next((r for r in manager.load_rules() if r.get("id") == rule_id), None)
            active = not bool((rule or {}).get("active", True))
            return _note("Regla activada." if active else "Regla desactivada.", manager.set_active(rule_id, active))
        if action == "pause":
            return _note("Regla en pausa: quien la mantiene no la recordará hasta que la reanudes.", manager.set_paused(rule_id))
        if action == "resume":
            return _note("Regla reanudada.", manager.set_paused(rule_id, paused=False))
    except rules_store.RulesStoreError as exc:
        # The store cannot be read or written: nothing reached the disk. The note says that; it must not read as «the rule
        # was gone» nor as the change asked for, which a ``False`` of the manager would have (T-386).
        logger.error("A rule of the alert store was not changed (%s)", type(exc).__name__)  # the type alone
        return dbc.Alert(RULE_NOT_CHANGED, color="danger", dismissable=True, duration=5000, className="mt-3")
    return _note("Acción desconocida.", ok=False)


def register_notifications_callbacks(app):
    """Register all callbacks for the notifications tab."""

    @app.callback(
        [Output("rules-list-container", "children"), Output("rule-save-status", "children", allow_duplicate=True)],
        [
            Input("reload-rules-btn", "n_clicks"),
            Input("create-rule-btn", "n_clicks"),
            Input("rule-modal-save", "n_clicks"),
            Input("rule-modal-cancel", "n_clicks"),
            Input({"type": RULE_CONFIRM_TYPE, "rule": ALL}, "submit_n_clicks"),
            Input({"type": RULE_ACTION_TYPE, "action": ALL, "rule": ALL}, "n_clicks"),
        ],
        # The tab draws the list itself when it is rendered (``rules_list_content``); a fire on mount
        # asked for the same list once more, one request per opening (T-330).
        prevent_initial_call=True,
    )
    def update_rules_list(reload_clicks, create_clicks, save_clicks, cancel_clicks, confirmations, actions):
        """Draw the rules list: after a click above it, and after an action on one of its cards (T-285, T-291)."""
        clicked = _clicked_action()
        note = dash.no_update if clicked is None else _act_on_rule(clicked)  # the action first: the list then shows what became of it
        return rules_list_content(), note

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
        if is_public_request():  # T-285: the public page creates no rule, as «Precios» answers nothing there
            raise PreventUpdate
        if n_clicks == 0:
            return ""

        try:
            manager = NotificationsManager()

            new_rule = {
                "id": f"rule_{int(utc_now().timestamp())}",
                "name": name or "Nueva regla de alerta",
                "description": description or "",
                "active": bool(is_active and is_active),
                "created_at": utc_stamp(utc_now()),
                "updated_at": utc_stamp(utc_now()),
                "conditions": [],
                "notification_channels": [{"type": "browser", "value": True}],
            }

            manager.save_rule(new_rule)
            return dbc.Alert(
                "Regla guardada correctamente.",
                color="success",
                dismissable=True,
                duration=3000,
                className="mt-3",
            )
        except rules_store.RulesStoreError as exc:
            # The store cannot be read or written: the rule was not saved, and the tab says so in a sentence of its own (T-386).
            logger.error("A rule was not saved (%s)", type(exc).__name__)  # the type alone
            return dbc.Alert(
                "Error al guardar la regla",
                color="danger",
                dismissable=True,
                duration=5000,
                className="mt-3",
            )
        except Exception as e:
            return dbc.Alert(
                f"Error al guardar la regla: {error_text(e)}",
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
