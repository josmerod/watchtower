"""Shared alert-rule store over ``data/alerts/rules.json``.

The Notifications tab reads its rules from the flat ``data/alerts/rules.json``
list. This module gives the tab, the watchers and other producers a small,
dependency-free API against that shared file:

* :func:`upsert_rule` — insert or update a rule by ``id`` (idempotent).
* :func:`resolve_rule` — remove a rule by ``id`` (the tab's ``delete_rule``
  semantics; a resolved alert disappears from the Notifications list).
* :func:`sync_freshness_rules` — map a DataFreshnessWatcher summary onto rules:
  stale/critical sources get a rule (critical→high, stale→medium), sources back
  to ``fresh`` get their rule resolved.
* :func:`sync_stack_cve_rules` — map the security ETL's stack matches onto
  rules: every CISA KEV CVE hitting a self-hosted stack service gets a HIGH
  rule; matches that aged out of the KEV window get resolved (T-081).
* :func:`sync_stack_eol_rules` — map the EOL ETL's product cycles onto rules:
  every stack product whose support ends within 90 days (or already past)
  gets a HIGH rule; products back in the clear get resolved (T-092).
* :func:`sync_price_rules` — map the price watch's snapshot onto rules: every
  watched product whose best price is at or under its target gets a rule (one
  per product, whatever how many platforms are under); products back above
  their target, or gone from the user's list, get resolved (T-145).
* :func:`pause_rule` — pause or resume a rule by ``id``. A producer that
  updates a paused rule keeps it paused (T-291): the rule stays quiet until
  it is resumed or resolves.
* :func:`set_rule_active` — deactivate or reactivate a rule made by hand.

Rules managed by the freshness sync are namespaced with
``FRESHNESS_RULE_PREFIX``, stack-CVE rules with ``STACK_CVE_RULE_PREFIX`` and
price-watch rules with ``PRICE_RULE_PREFIX``, so manually-created user rules
are never touched.

The store fails loudly (T-386). A store that does not exist is a first run: an
empty list. One that cannot be read, or that does not hold a list of rules,
raises a :class:`RulesStoreError`: nothing is logged in its place, and nothing
is written over it either, since every producer reads the store first. It is
written whole or not at all, and a write that fails raises too: nothing counts
as created or resolved before it is on the disk.
"""

from __future__ import annotations

import json
import re
import time
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from src.exceptions.base import WatchtowerError
from src.utils.file_system import get_project_root, write_json_whole

# Stable id prefix for watcher-managed freshness rules (never collide with user rules).
FRESHNESS_RULE_PREFIX = "data_freshness_"

# Stable id prefix for security-ETL-managed stack CVE rules (T-081) — KEV
# entries actively exploited that hit one of the self-hosted stack services.
STACK_CVE_RULE_PREFIX = "stack_cve_"

# Stable id prefix for EOL rules (T-092) — stack products whose support cycle
# ends within the alert horizon.
STACK_EOL_RULE_PREFIX = "stack_eol_"

# Stable id prefix for price-watch rules (T-145) — one per product of the
# user's list whose best price is at or under its target.
PRICE_RULE_PREFIX = "price_"

# Days-to-EOL at which a product gets its Notifications rule (aligned with the
# dashboard's 🔴 badge tier).
EOL_ALERT_DAYS = 90

# Freshness status -> alert severity (warn-level "stale" -> medium, "critical" -> high).
SEVERITY_BY_FRESHNESS: dict[str, str] = {"stale": "medium", "critical": "high"}

# Fields whose change turns an upsert into an update (bookkeeping fields excluded
# so repeated checks with unchanged freshness leave the rule byte-identical).
_PAYLOAD_FIELDS = ("name", "description", "severity", "status", "source_key", "age_hours")


class RulesStoreError(WatchtowerError):
    """The alert-rule store could not be read as the list of rules it holds, or could not be written.

    Nothing of the store was changed. The message says what failed and the type of what caused it, never a path:
    the callers write the type alone.
    """


class RulesStoreUnreadable(RulesStoreError):
    """The store exists and its text cannot be read."""


class RulesStoreCorrupt(RulesStoreError):
    """The store does not hold a list of rules: it is not JSON, or it is another kind of document."""


class RulesStoreWriteError(RulesStoreError):
    """The store could not be written. The file it had stays as it was."""


def default_rules_file() -> Path:
    """Return the shared rules file path under the project's ``data/`` dir."""
    return Path(get_project_root()) / "data" / "alerts" / "rules.json"


def load_rules(rules_file: Path | None = None) -> list[dict[str, Any]]:
    """Load all rules from the shared store.

    Args:
        rules_file: Explicit store path; defaults to ``data/alerts/rules.json``.

    Returns:
        The list of rule dicts. A store that does not exist is a first run: an empty list, and nothing is created.
        A store holding one lone rule object is read as a list of one.

    Raises:
        RulesStoreUnreadable: The store exists and its text cannot be read.
        RulesStoreCorrupt: The store is not JSON, or does not hold a list of rules. Nothing is written over it:
            every producer reads the store before changing it, so they all stop here.
    """
    path = rules_file or default_rules_file()
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except UnicodeDecodeError as exc:
        raise RulesStoreCorrupt(f"The alert-rule store does not hold a list of rules ({type(exc).__name__})") from exc
    except OSError as exc:
        raise RulesStoreUnreadable(f"The alert-rule store cannot be read ({type(exc).__name__})") from exc
    try:
        data = json.loads(text)
    except ValueError as exc:  # json.JSONDecodeError
        raise RulesStoreCorrupt(f"The alert-rule store does not hold a list of rules ({type(exc).__name__})") from exc
    if isinstance(data, dict) and "id" in data:
        return [data]
    if not isinstance(data, list) or not all(isinstance(rule, dict) for rule in data):
        raise RulesStoreCorrupt("The alert-rule store does not hold a list of rules")
    return data


def save_rules(rules: list[dict[str, Any]], rules_file: Path | None = None) -> None:
    """Persist the full rule list back to the shared store, whole or not at all.

    The text goes to a temporary file next to the store and replaces it in one step
    (:func:`src.utils.file_system.write_json_whole`), so a write that fails leaves the
    previous store where it was.

    Args:
        rules: Complete list of rule dicts to write.
        rules_file: Explicit store path; defaults to ``data/alerts/rules.json``.

    Raises:
        RulesStoreWriteError: The store could not be written, or ``rules`` hold a value JSON
            cannot encode. The store keeps what it had.
    """
    path = rules_file or default_rules_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)  # the folder comes with the first rule (T-255): write_json_whole makes none
        write_json_whole(path, rules)
    except (OSError, TypeError, ValueError) as exc:
        raise RulesStoreWriteError(f"The alert-rule store could not be written ({type(exc).__name__})") from exc


def freshness_rule_id(source_key: str) -> str:
    """Return the stable rule id for a freshness source key."""
    return f"{FRESHNESS_RULE_PREFIX}{source_key}"


def build_freshness_rule(record: dict[str, Any], now: float | None = None) -> dict[str, Any]:
    """Build the alert-rule dict for a stale/critical freshness record.

    Args:
        record: One entry of the freshness summary's ``sources`` list.
        now: Epoch used to derive the last-data timestamp from ``age_hours``
            (defaults to the current time).

    Returns:
        Rule dict with a stable id, severity mapped from the freshness status,
        and a Spanish message: ``Fuente {label} sin datos desde {timestamp} ({hours} h)``.
        The name is the card title in the Notifications tab (T-248).
    """
    now = time.time() if now is None else now
    name = str(record.get("label") or record.get("key") or "desconocida")
    age_hours = record.get("age_hours")
    if age_hours is None:
        message = f"Fuente {name} sin datos (archivo ausente)"
    else:
        last_data_at = datetime.fromtimestamp(now - age_hours * 3600, tz=UTC)
        message = f"Fuente {name} sin datos desde {last_data_at:%Y-%m-%d %H:%M} UTC ({age_hours:g} h)"
    return {
        "id": freshness_rule_id(str(record["key"])),
        "name": f"Frescura: {name}",
        "description": message,
        "severity": SEVERITY_BY_FRESHNESS.get(str(record.get("status")), "medium"),
        "status": record.get("status"),
        "source": "data_freshness",
        "source_key": record.get("key"),
        "age_hours": age_hours,
        "active": True,
        "auto_managed": True,
    }


def upsert_rule(rule: dict[str, Any], rules_file: Path | None = None) -> str:
    """Insert or update a rule by ``id`` — never duplicates.

    Args:
        rule: Rule dict keyed by its ``id``.
        rules_file: Explicit store path; defaults to ``data/alerts/rules.json``.

    Returns:
        One of ``"created"``, ``"updated"`` (payload changed), or
        ``"unchanged"`` (identical payload — file left untouched, keeping the
        operation idempotent across repeated checks).

    Raises:
        RulesStoreError: The store cannot be read, or the rule did not reach the disk.
    """
    rules = load_rules(rules_file)
    now_iso = datetime.now(UTC).isoformat()
    index = next((i for i, r in enumerate(rules) if isinstance(r, dict) and r.get("id") == rule.get("id")), None)

    if index is None:
        rules.append({**rule, "created_at": now_iso, "updated_at": now_iso})
        save_rules(rules, rules_file)
        return "created"

    existing = rules[index]
    if all(existing.get(field) == rule.get(field) for field in _PAYLOAD_FIELDS):
        return "unchanged"

    # The producer refreshes the message, not the user's decision: a paused rule stays paused (T-291).
    pause = {key: existing[key] for key in ("paused", "paused_at") if existing.get("paused")}
    rules[index] = {**rule, **pause, "created_at": existing.get("created_at", now_iso), "updated_at": now_iso}
    save_rules(rules, rules_file)
    return "updated"


def resolve_rule(rule_id: str, rules_file: Path | None = None) -> bool:
    """Remove a rule by ``id`` from the shared store.

    Args:
        rule_id: Id of the rule to clear.
        rules_file: Explicit store path; defaults to ``data/alerts/rules.json``.

    Returns:
        ``True`` if the rule was present and removed, ``False`` otherwise.

    Raises:
        RulesStoreError: The store cannot be read, or the removal did not reach the disk.
    """
    rules = load_rules(rules_file)
    remaining = [r for r in rules if not (isinstance(r, dict) and r.get("id") == rule_id)]
    if len(remaining) == len(rules):
        return False
    save_rules(remaining, rules_file)
    return True


def _change_rule(rule_id: str, changes: dict[str, Any], rules_file: Path | None = None) -> bool:
    """Write ``changes`` and a fresh ``updated_at`` into the rule ``rule_id``; ``None`` removes a field.

    Returns:
        ``True`` if the rule was found and changed, ``False`` if it is absent or already as asked. A store that cannot be read
        or written raises, as :func:`upsert_rule` does.
    """
    rules = load_rules(rules_file)
    rule = next((r for r in rules if isinstance(r, dict) and r.get("id") == rule_id), None)
    if rule is None or all(rule.get(field) == value for field, value in changes.items()):
        return False
    for field, value in changes.items():
        if value is None:
            rule.pop(field, None)
        else:
            rule[field] = value
    rule["updated_at"] = datetime.now(UTC).isoformat()
    save_rules(rules, rules_file)
    return True


def pause_rule(rule_id: str, paused: bool = True, rules_file: Path | None = None) -> bool:
    """Pause or resume a rule by ``id`` (T-291).

    A paused rule is one the user does not want to hear about for now. Its producer keeps
    it in step each cycle and :func:`upsert_rule` keeps it paused meanwhile; it resolves as
    any other when its condition clears, and comes back unpaused if the condition returns.
    A rule made by hand has :func:`set_rule_active` instead.

    Args:
        rule_id: Id of the rule.
        paused: ``True`` to pause it, ``False`` to resume it.
        rules_file: Explicit store path; defaults to ``data/alerts/rules.json``.

    Returns:
        ``True`` if the rule was found and changed; ``False`` if it is absent or already as asked.
    """
    if not paused:
        return _change_rule(rule_id, {"paused": None, "paused_at": None}, rules_file)  # the shape of a rule never paused
    if any(isinstance(r, dict) and r.get("id") == rule_id and r.get("paused") for r in load_rules(rules_file)):
        return False  # already paused: the date of its pause stays
    return _change_rule(rule_id, {"paused": True, "paused_at": datetime.now(UTC).isoformat()}, rules_file)


def set_rule_active(rule_id: str, active: bool, rules_file: Path | None = None) -> bool:
    """Deactivate or reactivate a rule made by hand: the tab's «Desactivar» and «Activar».

    A rule a producer manages is always active: :func:`pause_rule` is the way to silence it.

    Args:
        rule_id: Id of the rule.
        active: ``False`` to deactivate it, ``True`` to reactivate it.
        rules_file: Explicit store path; defaults to ``data/alerts/rules.json``.

    Returns:
        ``True`` if the rule was found and changed; ``False`` if it is absent or already as asked.
    """
    return _change_rule(rule_id, {"active": active}, rules_file)


def sync_freshness_rules(summary: dict[str, Any], rules_file: Path | None = None, now: float | None = None) -> dict[str, int]:
    """Sync a freshness summary onto the shared alert-rule store.

    For every source in the summary: ``stale``/``critical`` sources get their
    rule upserted (idempotent, keyed by ``data_freshness_{key}``); sources back
    to ``fresh`` get their rule resolved (removed). Rules for sources no longer
    in the registry are also cleaned up. Manually-created rules are untouched.

    Args:
        summary: Freshness summary dict (``sources`` list of records).
        rules_file: Explicit store path; defaults to ``data/alerts/rules.json``.
        now: Epoch used for message timestamps (defaults to the current time).

    Returns:
        Counts dict: ``created`` / ``updated`` / ``unchanged`` / ``resolved``.
    """
    counts = {"created": 0, "updated": 0, "unchanged": 0, "resolved": 0}
    managed_ids = {freshness_rule_id(str(r["key"])) for r in summary.get("sources", []) if "key" in r}

    for record in summary.get("sources", []):
        if "key" not in record:
            continue
        rule_id = freshness_rule_id(str(record["key"]))
        if record.get("status") in SEVERITY_BY_FRESHNESS:
            counts[upsert_rule(build_freshness_rule(record, now=now), rules_file=rules_file)] += 1
        elif resolve_rule(rule_id, rules_file=rules_file):
            counts["resolved"] += 1

    # Drop rules for sources removed from the registry (keys vanish from SOURCE_FILES).
    for rule in load_rules(rules_file):
        if isinstance(rule, dict) and str(rule.get("id", "")).startswith(FRESHNESS_RULE_PREFIX) and rule.get("id") not in managed_ids:
            if resolve_rule(str(rule["id"]), rules_file=rules_file):
                counts["resolved"] += 1

    return counts


def stack_cve_rule_id(repo_key: str, cve: str) -> str:
    """Return the stable rule id for one (stack repo, CVE) pair.

    The repo key (``owner/repo``) is slugified (``/`` and other unsupported
    characters become ``_``) and the CVE lowercased, so ids stay byte-stable
    across ETL runs regardless of upstream casing drift.
    """
    slug = re.sub(r"[^a-z0-9_-]+", "_", repo_key.lower().strip())
    return f"{STACK_CVE_RULE_PREFIX}{slug}_{cve.strip().lower()}"


def build_stack_cve_rule(repo_key: str, service_label: str, cve: str, product: str = "", date_added: str = "", ransomware: str = "") -> dict[str, Any]:
    """Build the HIGH alert rule for a KEV CVE hitting one stack service.

    Args:
        repo_key: Stack repo key (``owner/repo``, lowercase).
        service_label: Human label from the stack registry (e.g. ``home-assistant``).
        cve: CVE id (e.g. ``CVE-2026-1234``).
        product: KEV product name that triggered the match.
        date_added: KEV ``dateAdded`` for the entry.
        ransomware: KEV ransomware-campaign use (``Known``/``Unknown``).

    Returns:
        Rule dict with a stable ``stack_cve_{repo}_{cve}`` id, ``high``
        severity, and a Spanish message: ``CVE {cve} explotado activamente
        afecta a {service}``.
    """
    return {
        "id": stack_cve_rule_id(repo_key, cve),
        "name": f"CVE en tu stack: {service_label}",
        "description": f"CVE {cve} explotado activamente afecta a {service_label}",
        "severity": "high",
        "status": "known-exploited",
        "source": "stack_cves",
        "source_key": repo_key,
        "cve": cve,
        "product": product,
        "date_added": date_added,
        "ransomware": ransomware,
        "active": True,
        "auto_managed": True,
    }


def sync_stack_cve_rules(stack_matches: list[dict[str, Any]], rules_file: Path | None = None) -> dict[str, int]:
    """Sync stack-matching KEV CVEs onto the shared alert-rule store.

    Every current ``(repo, cve)`` match gets its HIGH rule upserted
    (idempotent, keyed by ``stack_cve_{repo}_{cve}``); matches that dropped
    out of the KEV window get their rule resolved (removed). Manually-created
    and freshness rules are untouched — cleanup only touches the
    ``stack_cve_`` namespace.

    Args:
        stack_matches: Match groups from
            :func:`src.etl.security.stack_cves.match_stack_to_kev`
            (``{"repo", "service_label", "cves": [...]}``).
        rules_file: Alert-rule store to write (defaults to ``data/alerts/rules.json``).

    Returns:
        Counts dict: ``created`` / ``updated`` / ``unchanged`` / ``resolved``.
    """
    counts = {"created": 0, "updated": 0, "unchanged": 0, "resolved": 0}
    managed_ids: set[str] = set()

    for group in stack_matches:
        repo_key = str(group.get("repo") or "")
        label = str(group.get("service_label") or repo_key)
        cves = group.get("cves")
        if not repo_key or not isinstance(cves, list):
            continue
        for cve_entry in cves:
            cve = str(cve_entry.get("cve") or "") if isinstance(cve_entry, dict) else ""
            if not cve:
                continue
            rule = build_stack_cve_rule(
                repo_key,
                label,
                cve,
                product=str(cve_entry.get("product") or ""),
                date_added=str(cve_entry.get("dateAdded") or ""),
                ransomware=str(cve_entry.get("ransomware") or ""),
            )
            managed_ids.add(str(rule["id"]))
            counts[upsert_rule(rule, rules_file=rules_file)] += 1

    # CVEs aged out of the KEV window (no longer matched) get their rule resolved.
    for rule in load_rules(rules_file):
        if isinstance(rule, dict) and str(rule.get("id", "")).startswith(STACK_CVE_RULE_PREFIX) and rule.get("id") not in managed_ids:
            if resolve_rule(str(rule["id"]), rules_file=rules_file):
                counts["resolved"] += 1

    return counts


def stack_eol_rule_id(product: str) -> str:
    """Return the stable rule id for one stack product's EOL alert."""
    slug = re.sub(r"[^a-z0-9_-]+", "_", product.lower().strip())
    return f"{STACK_EOL_RULE_PREFIX}{slug}"


def sync_stack_eol_rules(products: list[dict[str, Any]], rules_file: Path | None = None, today: date | None = None) -> dict[str, int]:
    """Sync stack-product support cycles onto the shared alert-rule store.

    Every tracked product whose ``nearest_eol`` falls within
    :data:`EOL_ALERT_DAYS` days (or is already past) gets a HIGH rule upserted
    (idempotent, keyed by ``stack_eol_{product}``); products back in the clear
    get their rule resolved. Untracked products are never touched, and neither
    is the rule of a tracked product that carries an ``error``: it could not be
    read in that run, so whether it is near its end is unknown, and unknown
    must not pass for "back in the clear".

    Args:
        products: Product records from
            :func:`src.etl.github.stack_eol_etl.fetch_stack_eol` (each carries
            ``product``, ``label``, ``tracked`` and, when tracked,
            ``days_to_eol``/``nearest_eol``; one that could not be read carries
            ``error`` and no date).
        rules_file: Alert-rule store to write (defaults to ``data/alerts/rules.json``).
        today: Reference date for the days computation (defaults to today).

    Returns:
        Counts dict: ``created`` / ``updated`` / ``unchanged`` / ``resolved``.
    """
    counts = {"created": 0, "updated": 0, "unchanged": 0, "resolved": 0}
    today = today or date.today()
    managed_ids: set[str] = set()

    for record in products:
        if not isinstance(record, dict) or not record.get("tracked"):
            continue
        product = str(record.get("product") or "")
        label = str(record.get("label") or product)
        if not product:
            continue
        rule_id = stack_eol_rule_id(product)
        if record.get("error"):
            # Not read in this run: its rule stays as the last good run left it (it counts as managed, so nothing resolves it below)
            managed_ids.add(rule_id)
            continue
        days = record.get("days_to_eol")
        if isinstance(days, (int, float)) and days <= EOL_ALERT_DAYS:
            state = "ya sin soporte" if days <= 0 else f"en {days:g} días"
            rule = {
                "id": rule_id,
                "name": f"Fin de soporte: {label}",
                "description": f"{label} queda sin soporte {state} ({record.get('nearest_eol') or 'fecha desconocida'})",
                "severity": "high",
                "status": "eol-approaching",
                "source": "stack_eol",
                "source_key": product,
                "nearest_eol": record.get("nearest_eol"),
                "days_to_eol": days,
                "active": True,
                "auto_managed": True,
            }
            managed_ids.add(rule_id)
            counts[upsert_rule(rule, rules_file=rules_file)] += 1

    # Products back inside the support window (or no longer emitting days) resolve.
    for rule in load_rules(rules_file):
        if isinstance(rule, dict) and str(rule.get("id", "")).startswith(STACK_EOL_RULE_PREFIX) and rule.get("id") not in managed_ids:
            if resolve_rule(str(rule["id"]), rules_file=rules_file):
                counts["resolved"] += 1

    return counts


def price_rule_id(product_id: str) -> str:
    """Return the stable rule id for one product of the price watch (its slug in the user's list)."""
    return f"{PRICE_RULE_PREFIX}{product_id}"


def format_amount(value: float, currency: str) -> str:
    """A price as the Spanish dashboard writes it: ``29,99 €``, ``1.234,56 €``, ``25,59 USD``."""
    text = f"{value:,.2f}".replace(",", "\xa0").replace(".", ",").replace("\xa0", ".")
    return f"{text} €" if currency == "EUR" else f"{text} {currency}".strip()


def _is_price(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def build_price_rule(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Build the alert rule of one watched product from its snapshot rows.

    Args:
        rows: The snapshot rows of one product, one per platform.

    Returns:
        The rule naming the cheapest of the platforms at or under the target and,
        after a semicolon, the other platforms under it too; None when no price
        is under the target. Its id (``price_<product id>``) is what makes the
        alert fire once per product: while the product stays under target the
        rule is upserted unchanged, and it resolves the moment no price is.
    """
    under = [row for row in rows if isinstance(row, dict) and row.get("under_target") and _is_price(row.get("price"))]
    if not under:
        return None
    best = min(under, key=lambda row: float(row["price"]))
    currency = str(best.get("currency") or "EUR")
    label = str(best.get("platform_label") or best.get("platform") or "")
    target = float(best["target_price"]) if _is_price(best.get("target_price")) else float(best["price"])
    description = f"{best.get('name')} a {format_amount(float(best['price']), currency)} en {label} (objetivo {format_amount(target, currency)})"
    others = [str(row.get("platform_label") or row.get("platform")) for row in sorted(under, key=lambda row: float(row["price"])) if row is not best]
    if others:
        description += f"; también en {', '.join(others)}"
    return {
        "id": price_rule_id(str(best.get("product_id") or "")),
        "name": f"Precio: {best.get('name')}",
        "description": description,
        "severity": "medium",
        "status": "under-target",
        "source": "price_watch",
        "source_key": str(best.get("product_id") or ""),
        "platform": best.get("platform"),
        "price": best["price"],
        "target_price": best.get("target_price"),
        "date": best.get("date"),
        "currency": currency,
        "active": True,
        "auto_managed": True,
    }


def sync_price_rules(rows: list[dict[str, Any]], rules_file: Path | None = None) -> dict[str, int]:
    """Sync the price watch's snapshot onto the shared alert-rule store.

    Every product with a price at or under its target gets its rule upserted
    (idempotent, keyed by ``price_<product id>``); a product back above its
    target, or absent from ``rows`` because it left the user's list, gets its
    rule resolved (removed). Manually-created, freshness and stack rules are
    untouched — cleanup only touches the ``price_`` namespace.

    Args:
        rows: The snapshot's ``rows`` (``data/price_watch/price_watch_latest.json``).
        rules_file: Alert-rule store to write (defaults to ``data/alerts/rules.json``).

    Returns:
        Counts dict: ``created`` / ``updated`` / ``unchanged`` / ``resolved``.
    """
    counts = {"created": 0, "updated": 0, "unchanged": 0, "resolved": 0}
    managed_ids: set[str] = set()
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        if isinstance(row, dict) and row.get("product_id"):
            grouped.setdefault(str(row["product_id"]), []).append(row)

    for product_id, product_rows in grouped.items():
        rule = build_price_rule(product_rows)
        if rule is None:
            if resolve_rule(price_rule_id(product_id), rules_file=rules_file):
                counts["resolved"] += 1
            continue
        managed_ids.add(str(rule["id"]))
        counts[upsert_rule(rule, rules_file=rules_file)] += 1

    # Products that left the list resolve their rule (their history file stays).
    for rule in load_rules(rules_file):
        if isinstance(rule, dict) and str(rule.get("id", "")).startswith(PRICE_RULE_PREFIX) and rule.get("id") not in managed_ids:
            if resolve_rule(str(rule["id"]), rules_file=rules_file):
                counts["resolved"] += 1

    return counts
