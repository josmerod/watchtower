"""Unit tests for the shared alert-rule store (src/alerts/rules_store.py).

All tests run against tmp_path rule files — the real ``data/alerts/rules.json``
is never touched.
"""

import functools
import json
import logging
import os
import threading
import time
from collections.abc import Callable
from contextlib import nullcontext
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from src.alerts import rules_store
from src.alerts.rules_store import (
    SEVERITY_BY_FRESHNESS,
    build_freshness_rule,
    build_price_rule,
    build_stack_cve_rule,
    load_rules,
    pause_rule,
    resolve_rule,
    save_rules,
    set_rule_active,
    stack_cve_rule_id,
    sync_freshness_rules,
    sync_price_rules,
    sync_stack_cve_rules,
    sync_stack_eol_rules,
    upsert_rule,
)
from src.exceptions.base import WatchtowerError
from src.utils.file_system import write_json_whole

NOW = 1_800_000_000.0


def _record(status="stale", age_hours=30.0, key="t", label="Test", exists=True):
    return {"key": key, "label": label, "path": f"{key}_latest.json", "exists": exists, "age_hours": age_hours, "status": status}


def _summary(*records):
    return {"checked_at": "2026-08-28T00:00:00+00:00", "counts": {}, "sources": list(records)}


class TestSeverityMapping:
    """Freshness status maps to alert severity."""

    def test_mapping(self):
        assert SEVERITY_BY_FRESHNESS == {"stale": "medium", "critical": "high"}


class TestBuildFreshnessRule:
    """Rule construction from a freshness record."""

    def test_stale_rule_shape_and_message(self):
        rule = build_freshness_rule(_record(), now=NOW)
        assert rule["id"] == "data_freshness_t"
        assert rule["name"] == "Frescura: Test"  # the card title in Notifications (T-248)
        assert rule["severity"] == "medium"
        assert rule["active"] is True
        expected_since = datetime.fromtimestamp(NOW - 30 * 3600, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")
        assert rule["description"] == f"Fuente Test sin datos desde {expected_since} UTC (30 h)"

    def test_critical_rule_is_high(self):
        rule = build_freshness_rule(_record(status="critical", age_hours=200.0), now=NOW)
        assert rule["severity"] == "high"
        assert rule["description"].endswith("(200 h)")

    def test_missing_file_rule(self):
        rule = build_freshness_rule(_record(status="critical", age_hours=None, exists=False), now=NOW)
        assert rule["severity"] == "high"
        assert rule["description"] == "Fuente Test sin datos (archivo ausente)"


class TestLoadSave:
    """Store read/write robustness."""

    def test_load_missing_file_is_empty(self, tmp_path: Path):
        assert load_rules(tmp_path / "nope.json") == []

    def test_load_wraps_lone_dict(self, tmp_path: Path):
        f = tmp_path / "rules.json"
        f.write_text(json.dumps({"id": "r1"}), encoding="utf-8")
        assert load_rules(f) == [{"id": "r1"}]

    @pytest.mark.parametrize("text", ["{not json", "", '{"rules": []}', "[1]"], ids=["not-json", "empty", "object", "list-without-objects"])
    def test_a_store_that_is_not_a_list_of_rules_raises(self, tmp_path: Path, text: str):
        f = tmp_path / "rules.json"
        f.write_text(text, encoding="utf-8")
        with pytest.raises(Exception) as failed:
            load_rules(f)
        assert type(failed.value) is rules_store.RulesStoreCorrupt

    def test_a_store_that_cannot_be_read_raises(self, tmp_path: Path):
        f = tmp_path / "rules.json"
        f.mkdir()  # a folder where the file should be: the read is refused on every platform
        with pytest.raises(Exception) as failed:
            load_rules(f)
        assert type(failed.value) is rules_store.RulesStoreUnreadable


CHANGES = ("freshness-sync", "stack-cve-sync", "stack-eol-sync", "price-sync", "upsert", "resolve", "pause", "activate")


def _every_change_of(store: Path) -> dict[str, Callable[[], object]]:
    """Every way a producer changes the store at ``store``, by name: the four syncs, then the calls the Notifications tab makes."""
    near = [{"product": "debian", "label": "Debian", "tracked": True, "days_to_eol": 30, "nearest_eol": "2026-10-10"}]
    return {
        "freshness-sync": lambda: sync_freshness_rules(_summary(_record()), rules_file=store, now=NOW),
        "stack-cve-sync": lambda: sync_stack_cve_rules([_stack_match()], rules_file=store),
        "stack-eol-sync": lambda: sync_stack_eol_rules(near, rules_file=store),
        "price-sync": lambda: sync_price_rules([_price_row("amazon", 29.99)], rules_file=store),
        "upsert": lambda: upsert_rule({"id": "rule_1", "name": "Hecho a mano"}, rules_file=store),
        "resolve": lambda: resolve_rule("price_mx-keys-s", rules_file=store),
        "pause": lambda: pause_rule("price_mx-keys-s", rules_file=store),
        "activate": lambda: set_rule_active("price_mx-keys-s", False, rules_file=store),
    }


class TestTheStoreFailsLoudly:
    """T-386 (1): a store that is not there is a first run; one that cannot be read, or that is not a list of rules, is an error, and nothing
    is written over it. ``load_rules`` used to log the failure and answer an empty store, so the next producer saved its rules over the file
    and every rule of the user was lost without a run failing."""

    @pytest.mark.parametrize("change", CHANGES)
    def test_a_corrupt_store_is_never_overwritten(self, tmp_path: Path, change: str):
        """The first test of the row: every producer reads the store before it changes it, so a file that is not JSON stops them all."""
        store = tmp_path / "rules.json"
        store.write_text("{not json", encoding="utf-8")

        with pytest.raises(Exception) as failed:
            _every_change_of(store)[change]()

        assert type(failed.value) is rules_store.RulesStoreCorrupt
        assert store.read_text(encoding="utf-8") == "{not json"
        assert [path.name for path in tmp_path.iterdir()] == ["rules.json"]  # neither a temporary file nor anything else

    @pytest.mark.parametrize("change", CHANGES)
    def test_a_store_that_cannot_be_read_is_never_overwritten(self, tmp_path: Path, change: str):
        store = tmp_path / "rules.json"
        store.mkdir()  # a folder where the file should be

        with pytest.raises(Exception) as failed:
            _every_change_of(store)[change]()

        assert type(failed.value) is rules_store.RulesStoreUnreadable
        assert store.is_dir() and [path.name for path in tmp_path.iterdir()] == ["rules.json"]

    def test_nothing_is_logged_in_place_of_the_error(self, tmp_path: Path, caplog: pytest.LogCaptureFixture):
        store = tmp_path / "rules.json"
        store.write_text("{not json", encoding="utf-8")
        with pytest.raises(Exception), caplog.at_level(logging.DEBUG):
            load_rules(store)
        assert caplog.text == ""

    def test_the_error_is_typed_and_its_message_names_no_file(self, tmp_path: Path):
        """The type is what the callers log; the message is one sentence naming the type of the cause, never a path: it reaches the tab."""
        store = tmp_path / "rules.json"
        store.write_text("{not json", encoding="utf-8")
        with pytest.raises(Exception) as failed:
            load_rules(store)
        assert isinstance(failed.value, WatchtowerError) and type(failed.value) is rules_store.RulesStoreCorrupt
        assert str(failed.value) == "The alert-rule store does not hold a list of rules (JSONDecodeError)"
        assert isinstance(failed.value.__cause__, json.JSONDecodeError)  # the failure itself stays for the traceback

        other = tmp_path / "elsewhere" / "rules.json"
        other.mkdir(parents=True)
        with pytest.raises(Exception) as refused:
            load_rules(other)
        assert type(refused.value) is rules_store.RulesStoreUnreadable and isinstance(refused.value.__cause__, OSError)
        assert str(tmp_path) not in str(failed.value) + str(refused.value)


THE_RULE_OF_THE_KEYBOARD = {"id": "price_mx-keys-s", "name": "Precio antiguo", "active": True, "auto_managed": True}  # made by the price watch: every change of CHANGES has something to write over it


def _a_store_whose_write_is_refused(store: Path) -> bytes:
    """A store with one rule, where the write is refused: a folder sits where ``write_json_whole`` puts its temporary file.

    Returns the bytes of the store, to check that they stay.
    """
    store.parent.mkdir(parents=True, exist_ok=True)
    store.write_text(json.dumps([THE_RULE_OF_THE_KEYBOARD]), encoding="utf-8")
    (store.parent / f"{store.name}.tmp").mkdir()
    return store.read_bytes()


class TestTheStoreIsWrittenWhole:
    """T-386 (2): the store is written whole or not at all, through ``write_json_whole``, and a write that fails is an error. ``save_rules``
    wrote onto the file itself and answered ``False``: a failure in the middle left half a file, and ``upsert_rule`` went on to answer
    ``created`` for a rule that never reached the disk."""

    @pytest.mark.parametrize("change", CHANGES)
    def test_a_write_that_fails_is_an_error_and_the_store_stays(self, tmp_path: Path, change: str):
        store = tmp_path / "rules.json"
        before = _a_store_whose_write_is_refused(store)

        with pytest.raises(Exception) as failed:
            _every_change_of(store)[change]()

        assert type(failed.value) is rules_store.RulesStoreWriteError
        assert store.read_bytes() == before
        assert sorted(path.name for path in tmp_path.iterdir()) == ["rules.json", "rules.json.tmp"]  # nothing else is left behind

    def test_the_store_is_written_as_write_json_whole_writes_it(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        store = tmp_path / "rules.json"
        written: list[tuple[Path, object]] = []

        def spy(path: Path, data: object) -> None:
            written.append((Path(path), data))
            write_json_whole(path, data)

        monkeypatch.setattr(rules_store, "write_json_whole", spy, raising=False)
        rule = {"id": "rule_1", "name": "Cursos de Python", "description": "Avisa de un curso de Python básico", "active": True}

        rules_store.save_rules([rule], store)

        assert written == [(store, [rule])] and store.parent.is_dir()  # the folder comes with the first rule (T-255): write_json_whole makes none
        assert store.read_text(encoding="utf-8") == json.dumps([rule], indent=2, ensure_ascii=False)  # two-space indent, the non-ASCII kept: the text of before

    def test_a_value_json_cannot_hold_fails_the_write_and_the_store_stays(self, tmp_path: Path):
        """``default=str`` used to write such a value as its text. The write fails now, and the store keeps what it had."""
        store = tmp_path / "rules.json"
        store.write_text(json.dumps([{"id": "rule_1", "name": "Antes"}]), encoding="utf-8")
        before = store.read_bytes()

        with pytest.raises(Exception) as failed:
            rules_store.save_rules([{"id": "rule_1", "name": "Antes", "until": date(2027, 1, 1)}], store)

        assert type(failed.value) is rules_store.RulesStoreWriteError and store.read_bytes() == before
        assert [path.name for path in tmp_path.iterdir()] == ["rules.json"]  # the half-written temporary file is removed


NOTHING = {"created": 0, "updated": 0, "unchanged": 0, "resolved": 0}


class TestTheProducersTakeTurns:
    """T-386 (4): the producers change one file, five workers of a cycle at most, and the dashboard with them. Every change is one
    transaction under a lock next to the store: two producers that read the same store at the same moment write in turn, and the
    second one changes what the first one left. The syncs used to be a row of read-modify-writes with no lock, one per rule.
    """

    @staticmethod
    def _at_once(monkeypatch: pytest.MonkeyPatch, calls: list[Callable[[], object]]) -> list:
        """Run ``calls`` in one thread each, all at once; return what each one answers.

        Every writer's first read of the store waits for the others' (the race of two producers at the same moment, every
        time), and the reads that follow are slow: without a lock every writer would read before any of them writes,
        and each write would drop the rules of the others. The answer of a writer is kept; an error one meets fails the test.
        """
        real_load = rules_store.load_rules
        gate = threading.Barrier(len(calls), timeout=30)
        writer = threading.local()
        outcomes: list[object] = [None] * len(calls)
        errors: list[BaseException] = []

        def load(rules_file=None):
            rules = real_load(rules_file)
            reads = getattr(writer, "reads", 0) + 1
            writer.reads = reads
            if reads == 1:
                gate.wait()  # every writer has read the same store: each one has decided what to change
            else:
                time.sleep(0.05)  # the read before the write: long enough for every writer without a lock to read too
            return rules

        def run(number: int) -> None:
            try:
                outcomes[number] = calls[number]()
            except BaseException as error:  # reported in the main thread
                errors.append(error)

        monkeypatch.setattr(rules_store, "load_rules", load)
        threads = [threading.Thread(target=run, args=(number,)) for number in range(len(calls))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)
        assert not any(thread.is_alive() for thread in threads), "a writer never ended"
        assert not errors, errors
        return outcomes

    @pytest.mark.parametrize("writers", [2, 3, 5], ids=["two", "three", "five"])
    def test_writers_at_once_lose_no_rule(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, writers: int):
        store = tmp_path / "rules.json"

        outcomes = self._at_once(monkeypatch, [functools.partial(upsert_rule, {"id": f"rule_{number}", "name": f"Regla {number}"}, rules_file=store) for number in range(writers)])

        assert outcomes == ["created"] * writers
        assert sorted(rule["id"] for rule in load_rules(store)) == [f"rule_{number}" for number in range(writers)]
        assert [path.name for path in tmp_path.iterdir()] == ["rules.json"]  # neither a lock nor a temporary file is left behind

    def test_two_syncs_at_once_keep_their_rules_and_the_users(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        store = tmp_path / "rules.json"
        upsert_rule({"id": "rule_manual", "name": "Hecho a mano"}, rules_file=store)
        summary = _summary(_record(), _record(key="other", label="Other", status="critical", age_hours=90.0))
        matches = [_stack_match(), _stack_match(cve="CVE-2026-2222")]

        freshness, cves = self._at_once(
            monkeypatch,
            [functools.partial(sync_freshness_rules, summary, rules_file=store, now=NOW), functools.partial(sync_stack_cve_rules, matches, rules_file=store)],
        )

        assert freshness == cves == {"created": 2, "updated": 0, "unchanged": 0, "resolved": 0}
        assert sorted(rule["id"] for rule in load_rules(store)) == ["data_freshness_other", "data_freshness_t", "rule_manual", "stack_cve_n8n-io_n8n_cve-2026-1234", "stack_cve_n8n-io_n8n_cve-2026-2222"]
        assert [path.name for path in tmp_path.iterdir()] == ["rules.json"]

    def test_a_sync_is_one_transaction_and_writes_the_store_once(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        store = tmp_path / "rules.json"
        written: list[int] = []
        real_save = rules_store.save_rules

        def counting_save(rules, rules_file=None):
            written.append(len(rules))
            real_save(rules, rules_file)

        monkeypatch.setattr(rules_store, "save_rules", counting_save)
        upsert_rule({"id": "rule_manual", "name": "Hecho a mano"}, rules_file=store)

        counts = sync_stack_cve_rules([_stack_match(cve=f"CVE-2026-{number:04d}") for number in range(4)], rules_file=store)

        assert counts["created"] == 4 and written == [1, 5]  # the rule made by hand, then the whole sync: it used to write once per rule
        assert len(load_rules(store)) == 5

    def test_a_producer_that_cannot_take_the_lock_in_time_gives_up_with_a_typed_error(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        store = tmp_path / "rules.json"
        upsert_rule({"id": "rule_1", "name": "Uno"}, rules_file=store)
        lock = store.with_name(f"{store.name}.lock")
        lock.write_text("another producer", encoding="utf-8")  # taken, and not old: nobody breaks it
        monkeypatch.setattr(rules_store, "LOCK_TIMEOUT_SECONDS", 0.2, raising=False)
        before = store.read_bytes()

        with pytest.raises(Exception) as failed:
            upsert_rule({"id": "rule_2", "name": "Dos"}, rules_file=store)

        assert type(failed.value) is rules_store.RulesStoreLocked
        assert store.read_bytes() == before and lock.read_text(encoding="utf-8") == "another producer"  # the store and a lock that is not ours
        assert [path.name for path in tmp_path.iterdir()] == ["rules.json", "rules.json.lock"]
        assert str(store) not in str(failed.value)

    def test_a_lock_left_by_a_process_that_died_is_broken(self, tmp_path: Path):
        store = tmp_path / "rules.json"
        store.write_text(json.dumps([{"id": "rule_1", "name": "Uno"}]), encoding="utf-8")
        lock = store.with_name(f"{store.name}.lock")
        lock.write_text("a process that died holding it", encoding="utf-8")
        old = time.time() - 10 * 60
        os.utime(lock, (old, old))

        assert upsert_rule({"id": "rule_2", "name": "Dos"}, rules_file=store) == "created"

        assert [rule["id"] for rule in load_rules(store)] == ["rule_1", "rule_2"]
        assert [path.name for path in tmp_path.iterdir()] == ["rules.json"]

    def test_the_lock_is_taken_for_the_change_and_never_left_behind(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        """The lock is taken once per change; a write that fails inside it leaves no lock to block the next producer."""
        store = tmp_path / "rules.json"
        before = _a_store_whose_write_is_refused(store)
        real_lock = getattr(rules_store, "file_lock", None)
        taken: list[Path] = []

        def spy(path, **timing):
            taken.append(Path(path))
            return real_lock(path, **timing) if real_lock else nullcontext()

        monkeypatch.setattr(rules_store, "file_lock", spy, raising=False)

        with pytest.raises(Exception) as failed:
            upsert_rule({"id": "rule_2", "name": "Dos"}, rules_file=store)

        assert type(failed.value) is rules_store.RulesStoreWriteError and store.read_bytes() == before
        assert taken == [store]
        assert sorted(path.name for path in tmp_path.iterdir()) == ["rules.json", "rules.json.tmp"]

    def test_nothing_to_write_takes_no_lock_and_creates_nothing(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        """The lock comes only with something to write (T-255): a rule that is already there, an absent rule or a sync with nothing to
        say takes none, and a store that was never written stays a folder that does not exist."""
        store = tmp_path / "data" / "alerts" / "rules.json"
        real_lock = getattr(rules_store, "file_lock", None)
        taken: list[Path] = []

        def spy(path, **timing):
            taken.append(Path(path))
            return real_lock(path, **timing) if real_lock else nullcontext()

        monkeypatch.setattr(rules_store, "file_lock", spy, raising=False)
        rule = {"id": "rule_1", "name": "Hecho a mano"}

        assert pause_rule("nope", rules_file=store) is False and not store.parent.exists()  # nothing to write, and no store to lock
        assert upsert_rule(rule, rules_file=store) == "created"
        assert upsert_rule(rule, rules_file=store) == "unchanged"
        assert sync_freshness_rules(_summary(_record(status="fresh", age_hours=1.0)), rules_file=store, now=NOW) == NOTHING
        assert sync_stack_cve_rules([], rules_file=store) == NOTHING

        assert taken == [store]  # the one change of them all
        assert [path.name for path in store.parent.iterdir()] == ["rules.json"]


BY_HAND = {"name": "Hecha a mano", "description": "Una regla mía, con sus campos", "active": True, "notes": "mía"}  # a rule made by hand: no ``auto_managed``


def _product(product: str, days: int = 30) -> dict:
    """A tracked product of the EOL ETL, ending support in ``days`` days (in years when far)."""
    return {"product": product, "label": product.capitalize(), "tracked": True, "days_to_eol": days, "nearest_eol": "2026-10-10" if days < 100 else "2028-05-01"}


# Per sync: the two calls that put it to work (one that makes rules, one that justifies none of its kind), the id of the
# rule it makes besides the one a rule made by hand holds, and the two ids under its namespace that no rule of its own has.
KINDS = {
    "freshness": {
        "held": "data_freshness_t",
        "orphan": "data_freshness_gone",
        "raise": lambda store: sync_freshness_rules(_summary(_record(), _record(key="other", label="Other", status="critical", age_hours=90.0)), rules_file=store, now=NOW),
        "clear": lambda store: sync_freshness_rules(_summary(_record(status="fresh", age_hours=1.0), _record(key="other", label="Other", status="fresh", age_hours=1.0)), rules_file=store, now=NOW),
        "made": "data_freshness_other",
    },
    "stack-cve": {
        "held": "stack_cve_n8n-io_n8n_cve-2026-1234",
        "orphan": "stack_cve_jellyfin_jellyfin_cve-2020-0001",
        "raise": lambda store: sync_stack_cve_rules([_stack_match(), _stack_match(cve="CVE-2026-2222")], rules_file=store),
        "clear": lambda store: sync_stack_cve_rules([], rules_file=store),
        "made": "stack_cve_n8n-io_n8n_cve-2026-2222",
    },
    "stack-eol": {
        "held": "stack_eol_debian",
        "orphan": "stack_eol_alpine",
        "raise": lambda store: sync_stack_eol_rules([_product("debian"), _product("ubuntu")], rules_file=store),
        "clear": lambda store: sync_stack_eol_rules([_product("debian", 600), _product("ubuntu", 600)], rules_file=store),
        "made": "stack_eol_ubuntu",
    },
    "price": {
        "held": "price_mx-keys-s",
        "orphan": "price_oldthing",
        "raise": lambda store: sync_price_rules([_price_row("amazon", 29.99), _price_row("shopmania", 35.0, product_id="m705", target=40.0, name="Logitech M705")], rules_file=store),
        "clear": lambda store: sync_price_rules([], rules_file=store),
        "made": "price_m705",
    },
}


def _the_other_kinds(kind: str) -> list[dict]:
    """One rule of each of the three kinds a sync does not make, as its sync makes it."""
    made = {
        "freshness": lambda: build_freshness_rule(_record(key="other", label="Other", status="critical", age_hours=90.0), now=NOW),
        "stack-cve": lambda: build_stack_cve_rule("jellyfin/jellyfin", "jellyfin", "CVE-2026-3333"),
        "stack-eol": lambda: {"id": "stack_eol_python", "name": "Fin de soporte: Python", "severity": "high", "status": "eol-approaching", "source": "stack_eol", "source_key": "python", "active": True, "auto_managed": True},
        "price": lambda: build_price_rule([_price_row("shopmania", 35.0, product_id="g502", target=40.0, name="Logitech G502")]),
    }
    return [make() for name, make in made.items() if name != kind]


class TestTheUsersRules:
    """T-386: the rules of the user are never touched. A sync makes and retires the rules it made (they carry ``auto_managed``, under
    its ids); a rule made by hand stays as it is, even under the id of a rule the sync wanted: it is neither written over nor
    deleted. The cleanup used to go by the id alone, and so did the upsert: a rule made by hand under the namespace of a sync
    was overwritten, and deleted when the sync stopped wanting that id."""

    @pytest.mark.parametrize("kind", list(KINDS))
    def test_a_sync_touches_only_the_rules_it_made(self, tmp_path: Path, kind: str):
        store = tmp_path / "rules.json"
        sync = KINDS[kind]
        by_hand = [{**BY_HAND, "id": sync["held"]}, {**BY_HAND, "id": sync["orphan"]}, {**BY_HAND, "id": "rule_1"}]
        others = _the_other_kinds(kind)
        save_rules([*by_hand, *others], rules_file=store)

        assert sync["raise"](store) == {"created": 1, "updated": 0, "unchanged": 1, "resolved": 0}  # its other rule is made; the id held by hand is left alone, and so is the orphan
        assert [rule["id"] for rule in load_rules(store)] == [*(rule["id"] for rule in by_hand), *(rule["id"] for rule in others), sync["made"]]

        assert sync["clear"](store) == {"created": 0, "updated": 0, "unchanged": 0, "resolved": 1}  # the rule it made goes; the ones made by hand stay, the orphan too

        assert load_rules(store) == [*by_hand, *others]  # every rule of the user, and every rule of the other kinds, field for field


class TestUpsertRule:
    """Idempotent upsert-by-id semantics."""

    def test_created_then_unchanged(self, tmp_path: Path):
        f = tmp_path / "rules.json"
        rule = build_freshness_rule(_record(), now=NOW)
        assert upsert_rule(rule, rules_file=f) == "created"
        assert upsert_rule(dict(rule), rules_file=f) == "unchanged"
        rules = load_rules(f)
        assert len(rules) == 1
        assert rules[0]["created_at"] == rules[0]["updated_at"]  # unchanged pass never rewrites

    def test_update_changes_payload_and_keeps_created_at(self, tmp_path: Path):
        f = tmp_path / "rules.json"
        upsert_rule(build_freshness_rule(_record(), now=NOW), rules_file=f)
        before = load_rules(f)[0]
        assert upsert_rule(build_freshness_rule(_record(age_hours=31.0), now=NOW), rules_file=f) == "updated"
        after = load_rules(f)
        assert len(after) == 1
        assert after[0]["created_at"] == before["created_at"]
        assert after[0]["description"].endswith("(31 h)")

    def test_upsert_never_duplicates_and_keeps_manual_rules(self, tmp_path: Path):
        f = tmp_path / "rules.json"
        f.write_text(json.dumps([{"id": "manual", "name": "Manual", "active": True}]), encoding="utf-8")
        for _ in range(3):
            upsert_rule(build_freshness_rule(_record(), now=NOW), rules_file=f)
        assert sorted(r["id"] for r in load_rules(f)) == ["data_freshness_t", "manual"]

    def test_the_folder_comes_with_the_first_rule(self, tmp_path: Path):
        """Reading a store that was never written creates nothing; the first rule written creates its folder (T-255)."""
        f = tmp_path / "data" / "alerts" / "rules.json"
        assert load_rules(f) == [] and not f.parent.exists()
        assert upsert_rule({"id": "manual", "name": "Manual", "active": True}, rules_file=f) == "created"
        assert f.is_file() and [r["id"] for r in load_rules(f)] == ["manual"]


class TestResolveRule:
    """Resolve (clear) semantics."""

    def test_removes_only_target(self, tmp_path: Path):
        f = tmp_path / "rules.json"
        f.write_text(json.dumps([{"id": "a"}, {"id": "data_freshness_t"}, {"id": "b"}]), encoding="utf-8")
        assert resolve_rule("data_freshness_t", rules_file=f) is True
        assert [r["id"] for r in load_rules(f)] == ["a", "b"]

    def test_absent_id_is_false(self, tmp_path: Path):
        f = tmp_path / "rules.json"
        f.write_text(json.dumps([{"id": "a"}]), encoding="utf-8")
        assert resolve_rule("nope", rules_file=f) is False
        assert resolve_rule("nope", rules_file=tmp_path / "nope.json") is False


class TestSyncFreshnessRules:
    """Full summary -> store sync."""

    def test_raise_idempotent_recover_lifecycle(self, tmp_path: Path):
        f = tmp_path / "rules.json"
        stale_summary = _summary(_record(), _record(key="ok", label="OK", status="fresh", age_hours=1.0))

        assert sync_freshness_rules(stale_summary, rules_file=f, now=NOW) == {"created": 1, "updated": 0, "unchanged": 0, "resolved": 0}
        assert sync_freshness_rules(stale_summary, rules_file=f, now=NOW)["unchanged"] == 1  # idempotent re-check

        recovered = _summary(_record(status="fresh", age_hours=1.0), _record(key="ok", label="OK", status="fresh", age_hours=1.0))
        assert sync_freshness_rules(recovered, rules_file=f, now=NOW)["resolved"] == 1
        assert load_rules(f) == []

    def test_all_fresh_leaves_store_untouched(self, tmp_path: Path):
        f = tmp_path / "rules.json"
        fresh = _summary(_record(status="fresh", age_hours=1.0))
        assert sync_freshness_rules(fresh, rules_file=f, now=NOW) == {"created": 0, "updated": 0, "unchanged": 0, "resolved": 0}
        assert not f.exists()

    def test_deregistered_source_gets_cleaned_up(self, tmp_path: Path):
        f = tmp_path / "rules.json"
        sync_freshness_rules(_summary(_record(key="gone")), rules_file=f, now=NOW)
        assert len(load_rules(f)) == 1
        sync_freshness_rules(_summary(_record(key="other", label="Other")), rules_file=f, now=NOW)
        assert [r["id"] for r in load_rules(f)] == ["data_freshness_other"]

    def test_old_english_name_is_renamed_in_place(self, tmp_path: Path):
        """A store written before T-248 holds the English names: the next sync renames the rule, no duplicate appears."""
        f = tmp_path / "rules.json"
        legacy = build_freshness_rule(_record(), now=NOW)
        legacy["name"] = "Freshness: Test"
        upsert_rule(legacy, rules_file=f)

        assert sync_freshness_rules(_summary(_record()), rules_file=f, now=NOW) == {"created": 0, "updated": 1, "unchanged": 0, "resolved": 0}

        rules = load_rules(f)
        assert [(rule["id"], rule["name"]) for rule in rules] == [("data_freshness_t", "Frescura: Test")]
        assert sync_freshness_rules(_summary(_record()), rules_file=f, now=NOW) == {"created": 0, "updated": 0, "unchanged": 1, "resolved": 0}


def _stack_match(repo="n8n-io/n8n", label="n8n", cve="CVE-2026-1234", product="n8n", ransomware="Known"):
    """Build one stack match group as produced by match_stack_to_kev."""
    return {
        "repo": repo,
        "service_label": label,
        "cves": [{"cve": cve, "product": product, "dateAdded": "2026-08-26", "title": f"🔴 {cve} — {product}", "ransomware": ransomware}],
    }


class TestBuildStackCveRule:
    """Stack CVE rule construction and id stability."""

    def test_rule_shape_and_message(self):
        rule = build_stack_cve_rule("home-assistant/core", "home-assistant", "CVE-2026-1234", product="HASSIO", date_added="2026-08-20", ransomware="Known")
        assert rule["id"] == "stack_cve_home-assistant_core_cve-2026-1234"
        assert rule["name"] == "CVE en tu stack: home-assistant"
        assert rule["description"] == "CVE CVE-2026-1234 explotado activamente afecta a home-assistant"
        assert rule["severity"] == "high"
        assert rule["source"] == "stack_cves" and rule["auto_managed"] is True and rule["active"] is True

    def test_rule_id_normalizes_repo_slug_and_cve_case(self):
        assert stack_cve_rule_id("JustArchiNET/ArchiSteamFarm", "CVE-2025-9276") == "stack_cve_justarchinet_archisteamfarm_cve-2025-9276"
        assert stack_cve_rule_id("n8n-io/n8n", "cve-2026-1234") == stack_cve_rule_id("n8n-io/n8n", "CVE-2026-1234")


class TestSyncStackCveRules:
    """Stack match -> store sync: raise, idempotence, resolve on aging out."""

    def test_raise_idempotent_resolve_lifecycle(self, tmp_path: Path):
        f = tmp_path / "rules.json"
        matches = [_stack_match(), _stack_match(repo="jellyfin/jellyfin", label="jellyfin", cve="CVE-2026-2222", product="JellyFin")]

        assert sync_stack_cve_rules(matches, rules_file=f) == {"created": 2, "updated": 0, "unchanged": 0, "resolved": 0}
        assert sync_stack_cve_rules(matches, rules_file=f)["unchanged"] == 2  # idempotent re-check
        assert len(load_rules(f)) == 2

        # One CVE ages out of the KEV window -> only that rule resolves.
        surviving = [matches[0]]
        assert sync_stack_cve_rules(surviving, rules_file=f)["resolved"] == 1
        assert [r["id"] for r in load_rules(f)] == ["stack_cve_n8n-io_n8n_cve-2026-1234"]

        # All clear -> store empty again.
        assert sync_stack_cve_rules([], rules_file=f)["resolved"] == 1
        assert load_rules(f) == []

    def test_freshness_sync_and_stack_sync_coexist(self, tmp_path: Path):
        f = tmp_path / "rules.json"
        sync_freshness_rules(_summary(_record()), rules_file=f, now=NOW)
        sync_stack_cve_rules([_stack_match()], rules_file=f)
        # Neither cleanup touches the other namespace.
        sync_freshness_rules(_summary(_record(status="fresh", age_hours=1.0)), rules_file=f, now=NOW)
        assert [r["id"] for r in load_rules(f)] == ["stack_cve_n8n-io_n8n_cve-2026-1234"]
        sync_stack_cve_rules([], rules_file=f)
        assert load_rules(f) == []

    def test_manual_rules_never_touched(self, tmp_path: Path):
        f = tmp_path / "rules.json"
        manual = [{"id": "manual", "name": "Manual", "active": True}, {"id": "data_freshness_t", "name": "Freshness", "active": True}]
        f.write_text(json.dumps(manual), encoding="utf-8")
        sync_stack_cve_rules([_stack_match()], rules_file=f)
        sync_stack_cve_rules([], rules_file=f)
        assert load_rules(f) == manual  # non-stack namespaces survive both syncs

    def test_new_cve_for_same_repo_gets_its_own_rule(self, tmp_path: Path):
        f = tmp_path / "rules.json"
        first = _stack_match(cve="CVE-2026-0001")
        both = [_stack_match(cve="CVE-2026-0001"), _stack_match(cve="CVE-2026-0002")]
        sync_stack_cve_rules([first], rules_file=f)
        sync_stack_cve_rules(both, rules_file=f)  # new CVE joins, old one still matched
        assert sorted(r["id"] for r in load_rules(f)) == ["stack_cve_n8n-io_n8n_cve-2026-0001", "stack_cve_n8n-io_n8n_cve-2026-0002"]


class TestStackEolRules:
    """Stack-product EOL rules (T-092): HIGH inside the 90-day horizon."""

    def test_eol_soon_gets_high_rule(self, tmp_path: Path):
        from src.alerts.rules_store import sync_stack_eol_rules

        f = tmp_path / "rules.json"
        products = [{"product": "debian", "label": "Debian", "tracked": True, "days_to_eol": 30, "nearest_eol": "2026-10-10"}]
        counts = sync_stack_eol_rules(products, rules_file=f, today=__import__("datetime").date(2026, 9, 10))
        assert counts["created"] == 1
        rule = load_rules(f)[0]
        assert rule["id"] == "stack_eol_debian"
        assert rule["name"] == "Fin de soporte: Debian"
        assert rule["severity"] == "high"
        assert "30 días" in rule["description"]

    def test_eol_far_no_rule_and_back_in_clear_resolves(self, tmp_path: Path):
        from datetime import date as _date

        from src.alerts.rules_store import sync_stack_eol_rules

        f = tmp_path / "rules.json"
        today = _date(2026, 9, 10)
        near = [{"product": "debian", "label": "Debian", "tracked": True, "days_to_eol": 30, "nearest_eol": "2026-10-10"}]
        far = [{"product": "debian", "label": "Debian", "tracked": True, "days_to_eol": 600, "nearest_eol": "2028-05-01"}]
        sync_stack_eol_rules(near, rules_file=f, today=today)
        assert sync_stack_eol_rules(far, rules_file=f, today=today)["resolved"] == 1
        assert load_rules(f) == []

    def test_past_eol_and_untracked_ignored(self, tmp_path: Path):
        from datetime import date as _date

        from src.alerts.rules_store import sync_stack_eol_rules

        f = tmp_path / "rules.json"
        products = [
            {"product": "n8n", "label": "n8n", "tracked": False},  # endoflife.date doesn't track it
            {"product": "old", "label": "Old", "tracked": True, "days_to_eol": -5, "nearest_eol": "2026-09-05"},
        ]
        sync_stack_eol_rules(products, rules_file=f, today=_date(2026, 9, 10))
        rules = load_rules(f)
        assert len(rules) == 1  # only the past-EOL product rules; untracked never
        assert "ya sin soporte" in rules[0]["description"]

    def test_a_product_that_could_not_be_read_keeps_its_rule(self, tmp_path: Path):
        """A failed read is not «back in the clear»: the ETL hands the sync a tracked record with an ``error`` and no date, and the
        sync used to resolve the rule of that product until a run read it again."""
        from datetime import date as _date

        from src.alerts.rules_store import sync_stack_eol_rules

        f = tmp_path / "rules.json"
        today = _date(2026, 9, 10)
        near = [{"product": "debian", "label": "Debian", "tracked": True, "days_to_eol": 30, "nearest_eol": "2026-10-10"}]
        unread = [{"product": "debian", "label": "Debian", "tracked": True, "days_to_eol": None, "nearest_eol": None, "error": "HTTP 503"}]
        sync_stack_eol_rules(near, rules_file=f, today=today)
        before = load_rules(f)

        assert sync_stack_eol_rules(unread, rules_file=f, today=today) == {"created": 0, "updated": 0, "unchanged": 0, "resolved": 0}
        assert load_rules(f) == before  # the rule stays as the last good run left it

        later = [{**near[0], "days_to_eol": 600, "nearest_eol": "2028-05-01"}]
        assert sync_stack_eol_rules(later, rules_file=f, today=today)["resolved"] == 1 and load_rules(f) == []  # a real answer still decides


def _price_row(platform, price, under=True, product_id="mx-keys-s", target=80.0, name="Logitech MX Keys S"):
    labels = {"amazon": "Amazon (camelcamelcamel)", "chollometro": "Chollometro", "shopmania": "ShopMania"}
    return {
        "product_id": product_id,
        "name": name,
        "platform": platform,
        "platform_label": labels[platform],
        "price": price,
        "previous_price": price,
        "target_price": target,
        "currency": "EUR",
        "date": "2026-12-01",
        "under_target": under,
    }


class TestBuildPriceRule:
    """Price-watch rules (T-145): one per product under its target, naming the cheapest platform."""

    def test_rule_shape_names_the_cheapest_platform_and_the_others_under_target(self):
        from src.alerts.rules_store import build_price_rule, price_rule_id

        rows = [_price_row("chollometro", 79.99), _price_row("amazon", 29.99)]
        rule = build_price_rule(rows)
        assert rule["id"] == price_rule_id("mx-keys-s") == "price_mx-keys-s"
        assert rule["name"] == "Precio: Logitech MX Keys S"
        assert rule["description"] == "Logitech MX Keys S a 29,99 € en Amazon (camelcamelcamel) (objetivo 80,00 €); también en Chollometro"
        assert (rule["severity"], rule["status"], rule["source"], rule["source_key"]) == ("medium", "under-target", "price_watch", "mx-keys-s")
        assert (rule["platform"], rule["price"], rule["target_price"], rule["date"], rule["currency"]) == ("amazon", 29.99, 80.0, "2026-12-01", "EUR")
        assert rule["active"] is True and rule["auto_managed"] is True

    def test_one_platform_under_target_is_named_alone_and_a_platform_above_is_left_out(self):
        from src.alerts.rules_store import build_price_rule

        rule = build_price_rule([_price_row("chollometro", 79.99, under=False), _price_row("amazon", 29.99)])
        assert rule["description"] == "Logitech MX Keys S a 29,99 € en Amazon (camelcamelcamel) (objetivo 80,00 €)"
        assert build_price_rule([_price_row("chollometro", 95.0, under=False)]) is None
        assert build_price_rule([]) is None

    def test_amounts_are_written_the_spanish_way(self):
        from src.alerts.rules_store import format_amount

        assert format_amount(29.99, "EUR") == "29,99 €"
        assert format_amount(1234.5, "EUR") == "1.234,50 €"
        assert format_amount(25.59, "USD") == "25,59 USD"


class TestSyncPriceRules:
    """sync_price_rules: raise once per product, idempotent while under target, resolve above it or when gone."""

    def test_raise_idempotent_resolve_lifecycle(self, tmp_path: Path):
        from src.alerts.rules_store import sync_price_rules

        f = tmp_path / "rules.json"
        rows = [_price_row("chollometro", 79.99), _price_row("amazon", 29.99)]
        assert sync_price_rules(rows, rules_file=f) == {"created": 1, "updated": 0, "unchanged": 0, "resolved": 0}
        assert sync_price_rules(rows, rules_file=f)["unchanged"] == 1
        cheaper = [_price_row("chollometro", 79.99), _price_row("amazon", 24.99)]
        assert sync_price_rules(cheaper, rules_file=f)["updated"] == 1  # the rule tells the new price
        above = [_price_row("chollometro", 95.0, under=False), _price_row("amazon", 85.0, under=False)]
        assert sync_price_rules(above, rules_file=f)["resolved"] == 1
        assert load_rules(f) == []

    def test_two_products_get_a_rule_each_and_the_one_that_leaves_is_resolved(self, tmp_path: Path):
        from src.alerts.rules_store import sync_price_rules

        f = tmp_path / "rules.json"
        rows = [_price_row("amazon", 29.99), _price_row("shopmania", 35.0, product_id="m705", target=40.0, name="Logitech M705")]
        assert sync_price_rules(rows, rules_file=f)["created"] == 2
        assert sorted(r["id"] for r in load_rules(f)) == ["price_m705", "price_mx-keys-s"]
        assert sync_price_rules(rows[:1], rules_file=f)["resolved"] == 1
        assert [r["id"] for r in load_rules(f)] == ["price_mx-keys-s"]

    def test_other_namespaces_and_manual_rules_never_touched(self, tmp_path: Path):
        from src.alerts.rules_store import save_rules, sync_price_rules

        f = tmp_path / "rules.json"
        sync_freshness_rules(_summary(_record()), rules_file=f)
        save_rules([*load_rules(f), {"id": "manual", "name": "Manual", "active": True}], rules_file=f)
        sync_price_rules([_price_row("amazon", 29.99)], rules_file=f)
        sync_price_rules([], rules_file=f)
        assert sorted(r["id"] for r in load_rules(f)) == ["data_freshness_t", "manual"]

    def test_a_retained_product_keeps_its_rule_as_it_is_whatever_the_rows_say(self, tmp_path: Path):
        """T-386 (5): the price watch names in ``retain`` a product it could not judge on every platform this run."""
        from src.alerts.rules_store import pause_rule, sync_price_rules

        f = tmp_path / "rules.json"
        keyboard = _price_row("amazon", 29.99)
        mouse = _price_row("shopmania", 35.0, product_id="m705", target=40.0, name="Logitech M705")
        sync_price_rules([keyboard, mouse], rules_file=f)
        pause_rule("price_m705", rules_file=f)
        before = {rule["id"]: rule for rule in load_rules(f)}

        # Absent from the rows (it would resolve), then back with another price (it would be rewritten): neither happens; the keyboard's rule is unchanged
        assert sync_price_rules([keyboard], rules_file=f, retain={"m705"}) == {"created": 0, "updated": 0, "unchanged": 1, "resolved": 0}
        assert sync_price_rules([keyboard, {**mouse, "price": 30.0}], rules_file=f, retain={"m705"}) == {"created": 0, "updated": 0, "unchanged": 1, "resolved": 0}
        assert load_rules(f) == list(before.values())

        # The keyboard's price moves: its rule is synced as usual, and the retained rule stays as it was, pause included
        counts = sync_price_rules([{**keyboard, "price": 24.99}, {**mouse, "price": 28.0}], rules_file=f, retain={"m705"})

        assert counts == {"created": 0, "updated": 1, "unchanged": 0, "resolved": 0}
        assert next(rule for rule in load_rules(f) if rule["id"] == "price_m705") == before["price_m705"]
        # A retained id that has no rule retains nothing: everything is synced as usual
        assert sync_price_rules([{**keyboard, "price": 24.99}], rules_file=f, retain={"a-product-without-a-rule", "m705"}) == {"created": 0, "updated": 0, "unchanged": 1, "resolved": 0}
        assert "price_m705" in {rule["id"] for rule in load_rules(f)}  # still there, though it is absent from the rows


class TestPausedRules:
    """A managed rule the user paused stays paused through the producer's updates (T-291)."""

    def test_a_paused_price_rule_stays_paused_while_its_price_moves(self, tmp_path: Path):
        from src.alerts.rules_store import pause_rule, sync_price_rules

        f = tmp_path / "rules.json"
        sync_price_rules([_price_row("amazon", 29.99)], rules_file=f)
        assert pause_rule("price_mx-keys-s", rules_file=f) is True
        assert pause_rule("price_mx-keys-s", rules_file=f) is False  # already paused
        (rule,) = load_rules(f)
        assert rule["paused"] is True and rule["paused_at"]

        assert sync_price_rules([_price_row("amazon", 24.99)], rules_file=f)["updated"] == 1  # the next cycle tells the new price…

        (rule,) = load_rules(f)
        assert rule["paused"] is True and "24,99" in rule["description"]  # …and the pause stays
        assert sync_price_rules([_price_row("amazon", 24.99)], rules_file=f)["unchanged"] == 1
        assert load_rules(f)[0]["paused"] is True

        assert sync_price_rules([_price_row("amazon", 95.0, under=False)], rules_file=f)["resolved"] == 1  # back above the target: it resolves as any other
        sync_price_rules([_price_row("amazon", 29.99)], rules_file=f)  # under again: a new alert, not a paused one
        assert "paused" not in load_rules(f)[0]

    def test_resume_clears_the_pause_and_its_date(self, tmp_path: Path):
        from src.alerts.rules_store import pause_rule, upsert_rule

        f = tmp_path / "rules.json"
        upsert_rule({"id": "data_freshness_t", "name": "Frescura: Test"}, rules_file=f)
        assert pause_rule("data_freshness_t", rules_file=f) is True
        assert pause_rule("data_freshness_t", paused=False, rules_file=f) is True
        assert pause_rule("data_freshness_t", paused=False, rules_file=f) is False

        rule = load_rules(f)[0]
        assert "paused" not in rule and "paused_at" not in rule and rule["created_at"] and rule["updated_at"]

    def test_a_freshness_rule_keeps_its_pause_too(self, tmp_path: Path):
        from src.alerts.rules_store import pause_rule

        f = tmp_path / "rules.json"
        sync_freshness_rules(_summary(_record()), rules_file=f, now=NOW)
        assert pause_rule("data_freshness_t", rules_file=f) is True

        counts = sync_freshness_rules(_summary(_record(age_hours=50.0)), rules_file=f, now=NOW)  # staler: the message changes

        assert counts["updated"] == 1 and load_rules(f)[0]["paused"] is True

    def test_an_absent_rule_creates_nothing(self, tmp_path: Path):
        from src.alerts.rules_store import pause_rule, set_rule_active

        assert pause_rule("nope", rules_file=tmp_path / "rules.json") is False
        assert set_rule_active("nope", False, rules_file=tmp_path / "rules.json") is False
        assert list(tmp_path.iterdir()) == []

    def test_set_rule_active_turns_a_hand_made_rule(self, tmp_path: Path):
        from src.alerts.rules_store import set_rule_active, upsert_rule

        f = tmp_path / "rules.json"
        upsert_rule({"id": "manual", "name": "Manual", "active": True}, rules_file=f)

        assert set_rule_active("manual", False, rules_file=f) is True
        assert load_rules(f)[0]["active"] is False
        assert set_rule_active("manual", False, rules_file=f) is False  # already as asked
        assert set_rule_active("manual", True, rules_file=f) is True
        assert load_rules(f)[0]["active"] is True
