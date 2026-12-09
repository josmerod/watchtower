"""Tests for the OpenRouter models catalog ETL (src/etl/benchmarks/openrouter_models_etl.py).

All parsing tests run against fixture payloads captured from the real API —
no live network access.
"""

import json
import logging

import pytest
import tenacity

from src.etl.benchmarks.openrouter_models_etl import (
    NEW_MODELS_CAP,
    diff_new_models,
    fetch_models_catalog,
    load_seen_map,
    parse_model,
    parse_price_per_mtok,
    run,
    save_json,
)
from src.etl.previous_file import ENDS_HERE
from src.exceptions.base import error_text
from src.exceptions.etl import ETLError

CUT = b'{"openai/gpt-5.2": "2026-08-28T00:00:00+0'  # the seen map, cut where a run died while writing: not JSON


def _what_the_decoder_says(text: str) -> str:
    """What the decoder of JSON says of ``text``, which is not JSON: a local message, the one the line quotes."""
    with pytest.raises(json.JSONDecodeError) as caught:
        json.loads(text)
    return str(caught.value)

# Raw records captured from https://openrouter.ai/api/v1/models (2026-08-28),
# trimmed to a representative subset. Pricing strings are per-token USD.
RAW_CATALOG = {
    "data": [
        {
            "id": "tencent/hy4-preview",
            "name": "Tencent: Hy4 preview",
            "created": 1787897375,
            "context_length": 1048576,
            "architecture": {"modality": "text->text", "input_modalities": ["text"], "output_modalities": ["text"], "tokenizer": "Other", "instruct_type": None},
            "pricing": {"prompt": "0.000000834", "completion": "0.000002501", "input_cache_read": "0.000000042"},
            "top_provider": {"context_length": 1048576, "max_completion_tokens": 64000, "is_moderated": False},
        },
        {
            "id": "openai/gpt-5.2",
            "name": "OpenAI: GPT-5.2",
            "created": 1767225600,
            "context_length": 400000,
            "architecture": {"modality": "text->text", "input_modalities": ["text"], "output_modalities": ["text"], "tokenizer": "GPT"},
            "pricing": {"prompt": "0.00000125", "completion": "0.00001"},
            "top_provider": {"context_length": 400000, "max_completion_tokens": 128000, "is_moderated": True},
        },
        {
            "id": "meta-llama/llama-4-free",
            "name": "Meta: Llama 4 (free)",
            "created": 1759276800,
            "context_length": 131072,
            "architecture": {"modality": "text->text", "input_modalities": ["text"], "output_modalities": ["text"], "tokenizer": "Llama"},
            "pricing": {"prompt": "0", "completion": "0"},
            "top_provider": {"context_length": 131072, "max_completion_tokens": 8192, "is_moderated": False},
        },
        {
            "id": "weird/negative-price",
            "name": "Weird: Negative Price",
            "created": 1759000000,
            "context_length": None,
            "architecture": {},
            "pricing": {"prompt": "-0.000001", "completion": "bogus"},
            "top_provider": None,
        },
        {"id": "", "name": "No id model", "created": 1780000000, "pricing": {}},
    ],
}


class TestParsePricePerMtok:
    """Per-token string to per-Mtok USD conversion."""

    def test_valid_strings(self):
        assert parse_price_per_mtok("0.000000834") == pytest.approx(0.834)
        assert parse_price_per_mtok("0.000002501") == pytest.approx(2.501)
        assert parse_price_per_mtok("0.00000125") == pytest.approx(1.25)

    def test_zero_is_free(self):
        assert parse_price_per_mtok("0") == 0.0

    def test_invalid_and_negative(self):
        assert parse_price_per_mtok(None) is None
        assert parse_price_per_mtok("bogus") is None
        assert parse_price_per_mtok("-0.000001") is None


class TestParseModel:
    """Raw record normalization."""

    @pytest.fixture
    def parsed(self):
        models = [m for m in (parse_model(r) for r in RAW_CATALOG["data"]) if m]
        assert len(models) == 4  # the empty-id record is dropped
        return models

    def test_first_model_fields(self, parsed):
        m = parsed[0]
        assert m["id"] == "tencent/hy4-preview"
        assert m["name"] == "Tencent: Hy4 preview"
        assert m["created"] == 1787897375
        assert m["created_iso"].startswith("2026-08-2")
        assert m["context_length"] == 1048576
        assert m["prompt_price_per_mtok"] == pytest.approx(0.834)
        assert m["completion_price_per_mtok"] == pytest.approx(2.501)
        assert m["provider"] == "tencent"
        assert m["modality"] == "text->text"
        assert m["input_modalities"] == ["text"]
        assert m["output_modalities"] == ["text"]

    def test_free_and_degenerate_pricing(self, parsed):
        free = next(m for m in parsed if m["id"] == "meta-llama/llama-4-free")
        assert free["prompt_price_per_mtok"] == 0.0
        assert free["completion_price_per_mtok"] == 0.0
        weird = next(m for m in parsed if m["id"] == "weird/negative-price")
        assert weird["prompt_price_per_mtok"] is None  # negative -> unknown
        assert weird["completion_price_per_mtok"] is None  # unparsable -> unknown
        assert weird["context_length"] is None

    def test_record_without_id_is_skipped(self):
        assert parse_model(RAW_CATALOG["data"][4]) is None


class TestDiffNewModels:
    """Seen-map diffing: baseline, single new model, cap."""

    NOW = "2026-08-28T12:00:00+00:00"

    @pytest.fixture
    def models(self):
        return [m for m in (parse_model(r) for r in RAW_CATALOG["data"]) if m]

    def test_baseline_first_run(self, models):
        """First run ever: nothing is 'new', everything is marked seen."""
        diff = diff_new_models(models, {}, self.NOW)
        assert diff["is_baseline"] is True
        assert diff["new_models"] == []
        assert set(diff["seen_map"]) == {m["id"] for m in models}
        assert all(v == self.NOW for v in diff["seen_map"].values())
        assert diff["tracked_since"] == self.NOW

    def test_two_known_one_new(self, models):
        """3 known ids + 1 unseen id -> exactly the unseen one in new_models."""
        seen = {models[1]["id"]: "2026-08-27T00:00:00+00:00", models[2]["id"]: "2026-08-27T00:00:00+00:00", models[3]["id"]: "2026-08-27T00:00:00+00:00"}
        diff = diff_new_models(models, seen, self.NOW)
        assert diff["is_baseline"] is False
        assert [m["id"] for m in diff["new_models"]] == [models[0]["id"]]
        assert diff["new_models"][0]["first_seen"] == self.NOW
        # seen-map is upserted, old stamps preserved.
        assert diff["seen_map"][models[1]["id"]] == "2026-08-27T00:00:00+00:00"
        assert diff["seen_map"][models[0]["id"]] == self.NOW
        assert diff["tracked_since"] == "2026-08-27T00:00:00+00:00"

    def test_cap_at_30_newest_first(self):
        """35 unseen models -> feed capped at NEW_MODELS_CAP, newest created first."""
        models = [{"id": f"vendor/model-{i}", "created": 1_700_000_000 + i} for i in range(35)]
        diff = diff_new_models(models, {}, self.NOW)  # baseline: feeds stay empty
        assert diff["new_models"] == []
        diff = diff_new_models(models, {"known/old": "2026-08-01T00:00:00+00:00"}, self.NOW)
        assert len(diff["new_models"]) == NEW_MODELS_CAP == 30
        created = [m["created"] for m in diff["new_models"]]
        assert created == sorted(created, reverse=True)
        assert diff["new_models"][0]["id"] == "vendor/model-34"
        # All 35 ids still land in the seen-map even though the feed is capped.
        assert len(diff["seen_map"]) == 36

    # A seen map of both kinds, as a file holds it since a stamp names its zone (T-409): the stamps of before, without
    # one, next to those of today. On the same day a space sorts before ``T`` whatever the hour, and ``min()`` over the
    # texts of the map took the late stamp of before for the first one tracked.
    EARLY_AS_TODAY = "2026-12-06T01:00:00+00:00"
    LATE_AS_BEFORE = "2026-12-06 23:00:00.000000"

    def test_tracked_since_is_the_oldest_instant_whatever_way_the_stamps_are_written(self, models):
        """The oldest stamp of the map by the instant it names. By their texts the run of eleven at night was taken for the first: a space sorts before ``T`` on the same day, whatever the hour."""
        seen = {m["id"]: self.EARLY_AS_TODAY for m in models}
        seen[models[0]["id"]] = self.LATE_AS_BEFORE
        assert min(seen.values()) == self.LATE_AS_BEFORE  # by their texts, the late one is the "oldest"

        diff = diff_new_models(models, seen, self.NOW)

        assert diff["tracked_since"] == self.EARLY_AS_TODAY  # the first instant tracked: one in the morning

    def test_tracked_since_comes_out_with_its_zone_when_the_oldest_stamp_of_the_map_carries_none(self, models):
        """The other way round, where the texts agree: the oldest is a stamp of before, and it comes out like every stamp of the file, its instant unchanged."""
        seen = {m["id"]: "2026-12-06T23:00:00+00:00" for m in models}
        seen[models[0]["id"]] = "2026-12-06 01:00:00.123456"  # as ``str`` of a clock without its zone writes it

        diff = diff_new_models(models, seen, self.NOW)

        assert diff["tracked_since"] == "2026-12-06T01:00:00.123456+00:00"

    def test_a_stamp_of_the_seen_map_that_names_no_moment_is_left_out_and_said_and_never_fails_the_run(self, models, caplog):
        """``min()`` never raised on such a stamp, and neither does the reader now: the oldest of those that name a moment is taken, a line at WARNING says how many were left out, and a map of none falls back to the clock of the run."""
        from src.etl.benchmarks import openrouter_models_etl as etl

        partly = {m["id"]: "not a date" for m in models}
        partly[models[0]["id"]] = "2026-08-27T00:00:00+00:00"
        wholly = {m["id"]: "not a date" for m in models}

        with caplog.at_level(logging.WARNING, logger=etl.logger.name):
            kept = diff_new_models(models, partly, self.NOW)
            first = [record.getMessage() for record in caplog.records]
            caplog.clear()
            fell_back = diff_new_models(models, wholly, self.NOW)
            second = [record.getMessage() for record in caplog.records]

        assert (kept["tracked_since"], fell_back["tracked_since"]) == ("2026-08-27T00:00:00+00:00", self.NOW)
        said = "Stamps of the seen-map that name no moment, left out of tracked_since: "
        assert (first, second) == ([said + "3"], [said + "4"])


class TestLoadSeenMap:
    def test_missing_file_returns_empty(self, tmp_path, monkeypatch):
        from src.etl.benchmarks import openrouter_models_etl as etl

        monkeypatch.setattr(etl, "get_data_dir", lambda: tmp_path)
        assert load_seen_map() == {}

    def test_a_seen_map_that_cannot_be_read_ends_the_run_before_the_catalog_is_asked(self, tmp_path, monkeypatch, caplog):
        """The first sightings are nowhere else once the map is written again: a run that cannot read it ends there, asks nothing and writes
        nothing (T-496). The table of ``test_unreadable_previous_file.py`` proves the reading way by way."""
        from src.etl.benchmarks import openrouter_models_etl as etl

        monkeypatch.setattr(etl, "get_data_dir", lambda: tmp_path)
        (tmp_path / "openrouter_seen_models.json").write_bytes(CUT)
        asked: list[int] = []
        monkeypatch.setattr(etl, "fetch_models_catalog", lambda: asked.append(1) or list(RAW_CATALOG["data"]))
        before = {path.name: path.read_bytes() for path in tmp_path.iterdir()}

        with caplog.at_level(logging.WARNING, logger=etl.logger.name), pytest.raises(ETLError) as caught:
            run()

        reason = f"The file of the run before could not be read whole (JSONDecodeError: {_what_the_decoder_says(CUT.decode('utf-8'))}): {ENDS_HERE}"
        assert error_text(caught.value) == f"ETLError: {reason}"
        assert [(record.levelno, record.getMessage()) for record in caplog.records] == [(logging.ERROR, reason)]
        assert asked == []
        assert {path.name: path.read_bytes() for path in tmp_path.iterdir()} == before


class TestFetchModelsCatalog:
    def test_failure_returns_none(self, monkeypatch):
        from src.etl.benchmarks import openrouter_models_etl as etl

        def _boom():
            raise RuntimeError("network down")

        monkeypatch.setattr(etl, "_fetch_raw", _boom)
        assert fetch_models_catalog() is None

    def test_a_failed_request_is_logged_by_its_type_never_by_its_message(self, monkeypatch, caplog):
        """The line of a failed request names the type of the error: its message repeats the address of the API."""
        from src.etl.benchmarks import openrouter_models_etl as etl

        def refusing():
            raise etl.requests.ConnectionError(f"connection refused for url: {etl.OPENROUTER_MODELS_URL}")

        monkeypatch.setattr(etl, "_fetch_raw", refusing)
        with caplog.at_level(logging.ERROR, logger=etl.logger.name):
            assert fetch_models_catalog() is None

        assert [record.getMessage() for record in caplog.records] == ["OpenRouter catalog fetch failed: ConnectionError"]

    def test_empty_data_returns_none(self, monkeypatch):
        from src.etl.benchmarks import openrouter_models_etl as etl

        monkeypatch.setattr(etl, "_fetch_raw", lambda: {"data": []})
        assert fetch_models_catalog() is None


class TestRun:
    """File persistence and last-good behaviour.

    Since T-362 / T-363 a run that reads nothing ends with ``RuntimeError`` instead of exiting 0. The fetch seam
    (``fetch_models_catalog``) keeps its contract and never raises: it answers ``None``, and the run decides.
    """

    def _last_good(self, tmp_path, monkeypatch):
        """The outputs of the last good run under ``tmp_path``, which ``get_data_dir`` now answers: their bytes by name."""
        from src.etl.benchmarks import openrouter_models_etl as etl

        monkeypatch.setattr(etl, "get_data_dir", lambda: tmp_path)
        (tmp_path / "openrouter_models_latest.json").write_text('{"total_models": 42}', encoding="utf-8")
        (tmp_path / "openrouter_seen_models.json").write_text('{"a/b": "2026-08-01"}', encoding="utf-8")
        return self._files(tmp_path)

    @staticmethod
    def _files(tmp_path):
        return {path.name: path.read_bytes() for path in tmp_path.iterdir()}

    def test_run_failure_keeps_last_good(self, tmp_path, monkeypatch):
        """The seam answers ``None``: the run fails, and nothing is written over the snapshot or the seen-map."""
        from src.etl.benchmarks import openrouter_models_etl as etl

        before = self._last_good(tmp_path, monkeypatch)
        monkeypatch.setattr(etl, "fetch_models_catalog", lambda: None)

        with pytest.raises(RuntimeError, match="OpenRouter models ETL read nothing"):
            run()

        assert json.loads((tmp_path / "openrouter_models_latest.json").read_text(encoding="utf-8"))["total_models"] == 42
        assert json.loads((tmp_path / "openrouter_seen_models.json").read_text(encoding="utf-8")) == {"a/b": "2026-08-01"}
        assert self._files(tmp_path) == before  # byte for byte, and no dated copy of a failure

    def test_run_a_failed_request_is_tried_four_times_and_fails_the_run(self, tmp_path, monkeypatch):
        """The request's own retries happen in ``_fetch_raw``; the seam answers ``None`` and the run ends with it."""
        from src.etl.benchmarks import openrouter_models_etl as etl

        before = self._last_good(tmp_path, monkeypatch)
        attempts = []

        def refusing(url, **kwargs):
            attempts.append(url)
            raise etl.requests.ConnectionError("connection refused")

        monkeypatch.setattr(etl.requests, "get", refusing)
        monkeypatch.setattr(etl._fetch_raw.retry, "wait", tenacity.wait_none())  # the shared policy waits between attempts; not here

        with pytest.raises(RuntimeError, match="OpenRouter models ETL read nothing"):
            run()

        assert len(attempts) == 4  # 1 + the 3 retries of @with_retry on _fetch_raw
        assert self._files(tmp_path) == before

    @pytest.mark.parametrize("body", [{"data": []}, {"detail": "not found"}], ids=["no model", "no data key"])
    def test_run_an_answer_without_models_fails_the_run(self, tmp_path, monkeypatch, body):
        """The request succeeded and gave nothing usable: nothing to save, and the run says so."""
        from src.etl.benchmarks import openrouter_models_etl as etl

        before = self._last_good(tmp_path, monkeypatch)
        monkeypatch.setattr(etl, "_fetch_raw", lambda: body)

        with pytest.raises(RuntimeError, match="OpenRouter models ETL read nothing"):
            run()

        assert self._files(tmp_path) == before

    def test_run_a_catalog_that_parses_to_zero_models_fails_the_run(self, tmp_path, monkeypatch):
        """Records came, but not one has a usable id: nothing to save, and the run says so instead of exiting 0."""
        from src.etl.benchmarks import openrouter_models_etl as etl

        before = self._last_good(tmp_path, monkeypatch)
        monkeypatch.setattr(etl, "fetch_models_catalog", lambda: [{"id": "", "name": "No id model"}])

        with pytest.raises(RuntimeError, match="OpenRouter models ETL read nothing: the catalog parsed to zero models"):
            run()

        assert self._files(tmp_path) == before

    def test_run_a_later_run_with_no_new_model_saves_the_catalog(self, tmp_path, monkeypatch):
        """Nothing new between two runs is a normal outcome, not a failure: the snapshot is saved, ``new_models`` is empty."""
        from src.etl.benchmarks import openrouter_models_etl as etl

        monkeypatch.setattr(etl, "get_data_dir", lambda: tmp_path)
        monkeypatch.setattr(etl, "fetch_models_catalog", lambda: list(RAW_CATALOG["data"]))
        run()  # the baseline
        run()  # the same catalog again

        latest = json.loads((tmp_path / "openrouter_models_latest.json").read_text(encoding="utf-8"))
        assert latest["is_baseline_run"] is False and latest["new_models"] == [] and latest["new_models_count"] == 0
        assert latest["total_models"] == 4  # the whole catalog is saved, new or not
        assert len(json.loads((tmp_path / "openrouter_seen_models.json").read_text(encoding="utf-8"))) == 4

    def test_run_baseline_writes_snapshot_and_seen_map(self, tmp_path, monkeypatch):
        from src.etl.benchmarks import openrouter_models_etl as etl

        monkeypatch.setattr(etl, "get_data_dir", lambda: tmp_path)
        monkeypatch.setattr(etl, "fetch_models_catalog", lambda: list(RAW_CATALOG["data"]))
        run()

        latest = json.loads((tmp_path / "openrouter_models_latest.json").read_text(encoding="utf-8"))
        assert latest["source"] == "openrouter.ai"
        assert latest["total_models"] == 4
        assert latest["is_baseline_run"] is True
        assert latest["new_models"] == []
        assert len(latest["models"]) == 4
        assert latest["models"][0]["id"] == "tencent/hy4-preview"  # newest first

        timestamped = list(tmp_path.glob("openrouter_models_2*.json"))
        assert len(timestamped) == 1

        seen = json.loads((tmp_path / "openrouter_seen_models.json").read_text(encoding="utf-8"))
        assert len(seen) == 4

    def test_run_second_pass_reports_only_new(self, tmp_path, monkeypatch):
        from src.etl.benchmarks import openrouter_models_etl as etl

        monkeypatch.setattr(etl, "get_data_dir", lambda: tmp_path)
        monkeypatch.setattr(etl, "fetch_models_catalog", lambda: list(RAW_CATALOG["data"]))
        run()
        # Next run the catalog gains one brand-new model (newest created date).
        extended = list(RAW_CATALOG["data"]) + [{"id": "newco/fresh-model", "name": "NewCo: Fresh", "created": 1787900000, "context_length": 8192, "pricing": {"prompt": "0.000002", "completion": "0.000006"}}]
        monkeypatch.setattr(etl, "fetch_models_catalog", lambda: extended)
        run()

        latest = json.loads((tmp_path / "openrouter_models_latest.json").read_text(encoding="utf-8"))
        assert latest["is_baseline_run"] is False
        assert latest["new_models_count"] == 1
        assert latest["new_models"][0]["id"] == "newco/fresh-model"
        assert latest["new_models"][0]["first_seen"]

        seen = json.loads((tmp_path / "openrouter_seen_models.json").read_text(encoding="utf-8"))
        assert len(seen) == 5

    def test_save_json_roundtrip(self, tmp_path, monkeypatch):
        from src.etl.benchmarks import openrouter_models_etl as etl

        monkeypatch.setattr(etl, "get_data_dir", lambda: tmp_path)
        out = save_json({"total_models": 4}, "openrouter_models_latest.json")
        assert out == tmp_path / "openrouter_models_latest.json"
        assert json.loads(out.read_text(encoding="utf-8"))["total_models"] == 4
