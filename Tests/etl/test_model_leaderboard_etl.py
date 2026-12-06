"""Tests for the keyless model leaderboard ETL (src/etl/benchmarks/model_leaderboard_etl.py).

Every payload is a fixture cut from the real answers of the sources (``Tests/etl/fixtures/model_leaderboard_*`` and
``arena_*``): no network. The ETL has one HTTP seam, ``_get``; these tests replace it with a fake that answers from
memory, counts the requests and can fail in the ways a source fails.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from urllib.parse import urlencode

import pytest
import requests
from pydantic import ValidationError

from src.etl.benchmarks import model_leaderboard_etl as etl
from src.models.benchmarks import ArenaImageEnvelopeModel, LlmLeaderboardEnvelopeModel, ModelLeaderboardEnvelopeModel, ModelLeaderboardRowModel
from src.watchers.data_freshness_watcher import newest_item_epoch

FIXTURES = Path(__file__).parent / "fixtures"
TEXT = ("config=text&split",)  # the text config of the Arena dataset; the image one is ``config=text_to_image``
NEEDLES = {"openrouter": ("openrouter.ai/api",), "modelsdev": ("models.dev",), "overall": (*TEXT, "overall"), "coding": (*TEXT, "coding"), "math": (*TEXT, "math"), "image": ("config=text_to_image",)}


def _load(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _records() -> list[dict]:
    return _load("model_leaderboard_openrouter.json")["data"]


def _fixture_bytes(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def _record(model_id: str) -> dict:
    (found,) = [rec for rec in _records() if rec.get("id") == model_id]
    return found


def _text_rows_with_arena() -> list[dict]:
    """Every text row of the fixture, parsed, joined with models.dev and with the three Arena text pages."""
    index = etl.index_modelsdev(etl.parse_modelsdev_catalog(_load("model_leaderboard_modelsdev.json")))
    rows = etl.build_text_rows(_records(), index)
    etl.join_arena(rows, _arena_text())
    return rows


def _arena_text() -> dict[str, list[dict]]:
    return {category: etl.parse_arena_page(_load(f"arena_text_{category}.json"), category) for category in ("overall", "coding", "math")}


def _row(rows: list[dict], model_id: str) -> dict:
    (found,) = [row for row in rows if row["id"] == model_id]
    return found


def _lookup(model_id: str, creator: str, name: str, *extra: str) -> dict:
    """The little a row needs for the models.dev lookup."""
    return {"id": model_id, "creator": creator, "name": name, "_lookup_ids": [model_id, *extra]}


def _raw(model_id: str, name: str, *, images: bool = False, **fields: object) -> dict:
    """A bare OpenRouter record: text in and out, making images too when ``images``; whatever else ``fields`` says."""
    record: dict = {"id": model_id, "name": name, "architecture": {"input_modalities": ["text"], "output_modalities": ["image", "text"] if images else ["text"]}}
    record.update(fields)
    return record


def _entry(model_name: str, rank: int = 1, votes: int = 10, organization: str = "acme", **fields: object) -> dict:
    """A row of an Arena board, as ``parse_arena_page`` gives it."""
    entry: dict = {
        "model_name": model_name,
        "organization": organization,
        "license": "Proprietary",
        "rating": 1500.0 - rank,
        "vote_count": votes,
        "rank": rank,
        "category": "overall",
        "leaderboard_publish_date": "2026-11-22",
    }
    entry.update(fields)
    return entry


def _read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


# --- the HTTP seam ---------------------------------------------------------------------------------------------


class _FakeResponse:
    """What ``requests.get`` returns, as far as the ETL reads it."""

    def __init__(self, status: int, headers: dict[str, str], content: bytes, url: str) -> None:
        self.status_code = status
        self.headers = headers
        self.content = content
        self.url = url


class _FakeHttp:
    """Answers ``requests.get`` from memory, so the ETL's own ``_get`` runs (its pause, its headers). A key is a tuple
    of substrings that must all be in the requested URL; an answer is an ``_Reply``, an exception to raise, or ``bytes``
    to answer with status 200."""

    def __init__(self, answers: dict[tuple[str, ...], object]) -> None:
        self.answers = answers
        self.calls: list[dict] = []
        self.sleeps: list[float] = []

    def __call__(self, url: str, *, params: dict | None = None, headers: dict | None = None, timeout: float | None = None) -> _FakeResponse:
        full = url + (f"?{urlencode(params)}" if params else "")
        self.calls.append({"url": full, "headers": dict(headers or {}), "timeout": timeout, "params": dict(params or {})})
        for needles, answer in self.answers.items():
            if all(needle in full for needle in needles):
                if isinstance(answer, Exception):
                    raise answer
                if isinstance(answer, bytes):
                    return _FakeResponse(200, {}, answer, full)
                return _FakeResponse(answer.status, dict(answer.headers), answer.body, full)
        raise AssertionError(f"unexpected request: {full}")

    def count(self, needle: str) -> int:
        return sum(1 for call in self.calls if needle in call["url"])


def _dead() -> etl._Reply:
    return etl._Reply(503, {}, b"", 0.1, "")


class _Clock:
    """A ``time.monotonic`` that moves only when a fake says so: a request that hangs, a pause."""

    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def _good_answers(**overrides: object) -> dict[tuple[str, ...], object]:
    answers: dict[tuple[str, ...], object] = {
        NEEDLES["openrouter"]: _fixture_bytes("model_leaderboard_openrouter.json"),
        NEEDLES["modelsdev"]: etl._Reply(200, {"ETag": '"etag-1"'}, _fixture_bytes("model_leaderboard_modelsdev.json"), 2.5, ""),
        NEEDLES["overall"]: _fixture_bytes("arena_text_overall.json"),
        NEEDLES["coding"]: _fixture_bytes("arena_text_coding.json"),
        NEEDLES["math"]: _fixture_bytes("arena_text_math.json"),
        NEEDLES["image"]: _fixture_bytes("arena_text_to_image.json"),
    }
    for name, answer in overrides.items():
        answers[NEEDLES[name]] = answer
    return answers


def _install(monkeypatch: pytest.MonkeyPatch, answers: dict[tuple[str, ...], object], data_dir: Path) -> _FakeHttp:
    """Replace the HTTP seam and point the ETL at ``data_dir``. The directory is a required argument: ``run()``
    must never be driven towards the checkout's data folder."""
    data_dir.mkdir(parents=True, exist_ok=True)  # the real get_data_dir() makes it too
    fake = _FakeHttp(answers)
    monkeypatch.setattr(etl.requests, "get", fake)
    monkeypatch.setattr(etl, "_LAST_REQUEST_AT", 0.0)
    monkeypatch.setattr(etl.time, "sleep", fake.sleeps.append)
    monkeypatch.setattr(etl, "get_data_dir", lambda: data_dir)
    return fake


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    """The ETL's data/benchmarks folder inside pytest's tmp_path."""
    return tmp_path / "data" / "benchmarks"


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [record.getMessage() for record in caplog.records if record.levelno == logging.WARNING]


def _errors(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [record.getMessage() for record in caplog.records if record.levelno >= logging.ERROR]


# --- names -----------------------------------------------------------------------------------------------------


class TestNormalizeName:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("Google: Gemini 4 Neon (High)", "gemini 4 neon"),
            ("Claude-Fable-5.2", "claude fable 5 2"),
            ("NVIDIA-Nemotron-3-Ultra-550B-A55B (NVFP4)", "nvidia nemotron 3 ultra 550b a55b"),
            ("MiniMax-M3.1-Flash", "minimax m3 1 flash"),
            ("GPT-Image-2.5 Sunburst", "gpt image 2 5 sunburst"),
            ("  FLUX.2 [max] ", "flux 2"),
            ("Kimi K3 (Max)", "kimi k3"),
            (None, ""),
            (123, "123"),
        ],
    )
    def test_case_punctuation_mode_and_provider_prefix_go(self, raw: object, expected: str) -> None:
        assert etl.normalize_name(raw) == expected

    def test_the_point_zero_of_a_version_says_nothing(self) -> None:
        # The Arena writes «Qwen-Image-3.0-Pro» where OpenRouter writes «Qwen Image 3 Pro».
        assert etl.normalize_name("Qwen-Image-3.0-Pro") == "qwen image 3 pro"
        assert etl.normalize_name("FLUX.2 Klein 4B") == "flux 2 klein 4b"  # not a version's .0
        assert etl.normalize_name("Llama-3.05") == "llama 3 05"

    def test_a_loose_name_drops_preview_beta_and_a_trailing_date(self) -> None:
        assert etl.loose_name("Grok 4.20 Beta (Reasoning, 0309)") == "grok 4 20"
        assert etl.loose_name("Qwen3.7-Max-Preview") == "qwen3 7 max"
        assert etl.loose_name("Mistral: Mistral Large 3 2512") == "mistral large 3"
        assert etl.loose_name("DeepSeek-V4.1-Flash-20260910 (Max)") == "deepseek v4 1 flash"
        assert etl.loose_name("Google: Gemini 2.5 Pro Preview 06-05") == "gemini 2 5 pro"
        # a number that is not a date stays
        assert etl.loose_name("Grok 4.20") == "grok 4 20"
        assert etl.loose_name("Claude Opus 4.6") == "claude opus 4 6"
        assert etl.loose_name("MiniMax-M3.1-Flash") == "minimax m3 1 flash"
        assert etl.loose_name(None) == ""


# --- OpenRouter ------------------------------------------------------------------------------------------------


class TestOpenRouterParsing:
    def test_a_scored_record_gets_every_field(self) -> None:
        row = etl.parse_openrouter_record(_record("anthropic/claude-fable-5.2"))
        assert row is not None
        assert row["id"] == "anthropic/claude-fable-5.2"
        assert row["name"] == "Anthropic: Claude Fable 5.2"
        assert row["creator"] == "anthropic"
        assert row["price_input_per_1m"] == 8.0
        assert row["price_output_per_1m"] == 40.0
        assert row["price_cache_read_per_1m"] == 0.2
        assert row["price_blended_3_to_1"] == 16.0  # (3 x 8 + 40) / 4
        assert row["context_length"] == 1_000_000
        assert row["max_output_tokens"] == 128_000
        assert row["intelligence_index"] == 64.8
        assert row["aa_sub_indexes"] == {
            "finance_and_accounting_index": 64.7,
            "strategy_and_ops_index": 67.4,
            "legal_index": 63.3,
            "healthcare_and_medical_index": 65.4,
            "engineering_index": 72.8,
            "economics_index": 66.5,
        }
        assert row["release_date"] is None  # models.dev gives it, not OpenRouter
        assert row["open_weights"] is False  # no Hugging Face repository
        assert row["provenance"] == {
            "price": ["openrouter"],
            "intelligence_index": ["openrouter"],
            "arena": [],
            "release_date": [],
            "knowledge_cutoff": [],
            "open_weights": [],
            "context_length": ["openrouter"],
            "max_output_tokens": ["openrouter"],
        }

    def test_a_negative_price_is_a_dynamic_router_and_carries_no_price(self) -> None:
        row = etl.parse_openrouter_record(_record("openrouter/auto"))
        assert row is not None
        assert row["price_input_per_1m"] is None
        assert row["price_output_per_1m"] is None
        assert row["price_blended_3_to_1"] is None
        assert row["provenance"]["price"] == []
        assert row["creator"] == "openrouter"
        assert row["max_output_tokens"] is None  # null at the source
        assert row["provenance"]["max_output_tokens"] == []

    def test_prices(self) -> None:
        assert etl.parse_price_per_1m("0") == 0.0  # free costs zero
        assert etl.parse_price_per_1m("-1") is None
        assert etl.parse_price_per_1m("bogus") is None
        assert etl.parse_price_per_1m(None) is None
        assert etl.parse_price_per_1m("0.000000834") == 0.834

    def test_sub_indexes_keep_their_names_and_the_intelligence_index_stays_apart(self) -> None:
        row = etl.parse_openrouter_record(_record("anthropic/claude-opus-4.6"))
        assert row is not None
        assert row["intelligence_index"] is None
        assert row["aa_sub_indexes"] == {"multilingual_index": 0.922}
        assert row["provenance"]["intelligence_index"] == []

    def test_a_record_without_intelligence_data_has_no_indexes(self) -> None:
        row = etl.parse_openrouter_record(_record("openai/gpt-4.1"))
        assert row is not None
        assert (row["intelligence_index"], row["aa_sub_indexes"]) == (None, {})
        assert row["knowledge_cutoff"] == "2024-06-30"
        assert row["provenance"]["knowledge_cutoff"] == ["openrouter"]

    def test_an_alias_names_its_creator_without_the_tilde(self) -> None:
        row = etl.parse_openrouter_record(_record("~google/gemini-neon-latest"))
        assert row is not None
        assert row["creator"] == "google"
        assert "google/gemini-4-neon" in row["_lookup_ids"]  # the alias target is looked up too

    def test_a_record_without_id_is_skipped(self) -> None:
        assert etl.parse_openrouter_record({"name": "a record without id"}) is None
        assert etl.parse_openrouter_record("not a record") is None

    def test_the_text_rule_keeps_every_model_that_answers_text(self) -> None:
        assert etl.is_text_record(_record("google/gemini-4-neon"))
        assert etl.is_text_record(_record("google/gemini-3-pro-image"))  # text and image out
        assert etl.is_text_record(_record("openrouter/auto"))
        assert not etl.is_text_record(_record("bytedance-seed/seedream-5-5"))  # image out only
        assert etl.is_text_record({"architecture": {}})  # declares no modality: kept
        assert not etl.is_text_record({"architecture": {"input_modalities": ["image"], "output_modalities": ["text"]}})

    def test_context_and_knowledge_come_from_openrouter(self) -> None:
        row = etl.parse_openrouter_record(_record("openrouter/auto"))
        assert row is not None
        assert row["context_length"] == 2_000_000
        assert row["knowledge_cutoff"] is None


class TestPricePerImage:
    def test_a_model_billed_per_image_gets_its_price(self) -> None:
        row = etl.parse_openrouter_record(_record("bytedance-seed/seedream-5-5"))
        assert row is not None
        assert row["price_per_image"] == 0.008

    def test_pricing_image_of_a_text_model_is_a_price_per_token_and_stays_out(self) -> None:
        # On a text model OpenRouter's pricing.image is what an image *input* costs per token (it equals pricing.prompt).
        for model_id in ("google/gemini-4-neon", "google/gemini-3-pro-image"):
            row = etl.parse_openrouter_record(_record(model_id))
            assert row is not None, model_id
            assert row["price_per_image"] is None

    def test_a_model_billed_per_token_has_no_price_per_image(self) -> None:
        row = etl.parse_openrouter_record(_record("microsoft/mai-image-2.7"))
        assert row is not None
        assert row["price_per_image"] is None


# --- models.dev ------------------------------------------------------------------------------------------------


class TestModelsDev:
    @pytest.fixture
    def index(self) -> etl.ModelsDevIndex:
        return etl.index_modelsdev(etl.parse_modelsdev_catalog(_load("model_leaderboard_modelsdev.json")))

    def test_the_catalog_is_trimmed_to_what_the_join_needs(self) -> None:
        entries = etl.parse_modelsdev_catalog(_load("model_leaderboard_modelsdev.json"))
        assert len(entries) == 11
        (fable,) = [entry for entry in entries if entry["provider"] == "anthropic" and entry["id"] == "claude-fable-5-2"]
        assert fable == {
            "provider": "anthropic",
            "id": "claude-fable-5-2",
            "name": "Claude Fable 5.2",
            "canonical_model_id": "anthropic/claude-fable-5-2",
            "release_date": "2026-11-09",
            "knowledge": "2026-06",
            "open_weights": False,
            "limit": {"context": 1_000_000, "output": 128_000},
            "cost": {"input": 8.0, "output": 40.0, "cache_read": 0.2},
        }
        (opus,) = [entry for entry in entries if entry["provider"] == "anthropic" and entry["id"] == "claude-opus-4-6"]
        assert opus["canonical_model_id"] is None  # absent at the source
        assert etl.parse_modelsdev_catalog({}) == []
        assert etl.parse_modelsdev_catalog({"acme": {"models": {"widget": "not a dict"}}}) == []

    def test_the_exact_canonical_id_wins_and_the_entry_of_the_same_provider_is_preferred(self, index: etl.ModelsDevIndex) -> None:
        entry, route = index.lookup(_lookup("google/gemini-4-neon", "google", "Google: Gemini 4 Neon"))
        assert route == "canonical"
        assert entry is not None and entry["provider"] == "google"  # not cortecs, that lists it at another price

    def test_the_dot_and_dash_variant_of_the_canonical_id_joins(self, index: etl.ModelsDevIndex) -> None:
        entry, route = index.lookup(_lookup("anthropic/claude-fable-5.2", "anthropic", "Anthropic: Claude Fable 5.2"))
        assert route == "canonical_variant"
        assert entry is not None and entry["release_date"] == "2026-11-09"

    def test_a_batch_variant_finds_its_base_model(self, index: etl.ModelsDevIndex) -> None:
        entry, route = index.lookup(_lookup("anthropic/claude-opus-4.5:batch", "anthropic", "Anthropic: Claude Opus 4.5 (batch)", "anthropic/claude-4.5-opus-20251124", "anthropic/claude-opus-4.5"))
        assert route == "canonical_variant"
        assert entry is not None and entry["release_date"] == "2025-11-24"

    def test_the_canonical_id_joins_up_to_case_and_a_dot_or_a_dash(self, index: etl.ModelsDevIndex) -> None:
        # models.dev lists MiniMax-M3.1-Flash; OpenRouter writes minimax-m3.1-flash.
        entry, route = index.lookup(_lookup("minimax/minimax-m3.1-flash", "minimax", "MiniMax: MiniMax M3.1 Flash"))
        assert route == "canonical_variant"
        assert entry is not None and entry["id"] == "MiniMax-M3.1-Flash"

    def test_the_provider_and_the_name_join_when_no_canonical_id_matches(self, index: etl.ModelsDevIndex) -> None:
        # The entry of GPT-4.1 at models.dev has no canonical id.
        entry, route = index.lookup(_lookup("openai/gpt-4.1", "openai", "OpenAI: GPT-4.1", "openai/gpt-4.1-2025-04-14"))
        assert route == "provider_name"
        assert entry is not None and entry["id"] == "gpt-4.1"

    def test_a_name_two_entries_of_the_provider_share_joins_nothing(self) -> None:
        index = etl.index_modelsdev(etl.parse_modelsdev_catalog({"acme": {"models": {"widget-fast": {"name": "Widget 2", "open_weights": True}, "widget-pro": {"name": "Widget 2", "open_weights": False}}}}))
        assert index.lookup(_lookup("acme/widget-2:free", "acme", "Acme: Widget 2 (free)", "acme/widget-2")) == (None, "ambiguous")

    def test_nothing_matches_when_the_provider_differs(self) -> None:
        index = etl.index_modelsdev(etl.parse_modelsdev_catalog({"openai": {"models": {"gpt-4.1": {"name": "GPT-4.1"}}}}))
        assert index.lookup(_lookup("acme/gpt-4.1", "acme", "GPT-4.1")) == (None, "none")

    def test_the_join_fills_release_date_weights_and_the_missing_knowledge_cutoff(self) -> None:
        fable = _row(_text_rows_with_arena(), "anthropic/claude-fable-5.2")
        assert fable["release_date"] == "2026-11-09"
        assert fable["provenance"]["release_date"] == ["modelsdev"]
        assert fable["knowledge_cutoff"] == "2026-06"  # OpenRouter gives none
        assert fable["provenance"]["knowledge_cutoff"] == ["modelsdev"]
        assert fable["open_weights"] is False
        assert fable["provenance"]["open_weights"] == ["modelsdev"]

    def test_openrouter_wins_the_knowledge_cutoff_and_the_price(self) -> None:
        gpt = _row(_text_rows_with_arena(), "openai/gpt-4.1")
        assert gpt["knowledge_cutoff"] == "2024-06-30"  # models.dev says 2024-04
        assert gpt["provenance"]["knowledge_cutoff"] == ["openrouter"]
        assert gpt["price_input_per_1m"] == 2.0 and gpt["provenance"]["price"] == ["openrouter"]
        assert gpt["release_date"] == "2025-04-14"  # joined through the provider and the name

    def test_open_weights_is_true_when_either_source_says_so(self) -> None:
        rows = _text_rows_with_arena()
        ling = _row(rows, "inclusionai/ling-3.2-flash")  # models.dev says False, OpenRouter lists a Hugging Face repository
        assert ling["open_weights"] is True
        assert ling["provenance"]["open_weights"] == ["modelsdev", "openrouter"]
        nemotron = _row(rows, "nvidia/nemotron-3-ultra-550b-a55b")  # no models.dev entry in the fixture
        assert nemotron["open_weights"] is True
        assert nemotron["provenance"]["open_weights"] == ["openrouter"]
        mimo = _row(rows, "xiaomi/mimo-v2.6-pro-ultraspeed")  # models.dev says True, no repository
        assert mimo["open_weights"] is True
        assert mimo["provenance"]["open_weights"] == ["modelsdev"]
        kimi = _row(rows, "moonshotai/kimi-k3")  # both say so
        assert kimi["provenance"]["open_weights"] == ["modelsdev", "openrouter"]

    def test_the_price_falls_back_to_models_dev_when_openrouter_gives_none(self) -> None:
        index = etl.index_modelsdev(etl.parse_modelsdev_catalog({"openrouter": {"models": {"openrouter/auto": {"canonical_model_id": "openrouter/auto", "cost": {"input": 1.5, "output": 6}}}}}))
        auto = etl.parse_openrouter_record(_record("openrouter/auto"))
        assert auto is not None
        etl.join_modelsdev(auto, index)
        assert auto["price_input_per_1m"] == 1.5
        assert auto["price_output_per_1m"] == 6.0
        assert auto["price_blended_3_to_1"] == 2.625  # (3 x 1.5 + 6) / 4
        assert auto["provenance"]["price"] == ["modelsdev"]

    def test_release_dates(self) -> None:
        assert etl.clean_release_date("2026-11-09") == "2026-11-09"
        assert etl.clean_release_date("2026-11") == "2026-11"  # the source gives no day
        assert etl.clean_release_date("1970-01-01") is None  # a placeholder
        assert etl.clean_release_date("1970") is None
        assert etl.clean_release_date("yesterday") is None
        assert etl.clean_release_date(None) is None
        assert etl.clean_release_date("2026-13-40") is None

    # --- the other ways in: the catalog files OpenRouter's models under other providers ----------------------

    def test_the_catalogs_copy_of_the_openrouter_listing_joins_by_openrouter_id(self) -> None:
        # models.dev keeps OpenRouter's own catalog under the provider "openrouter". Its models have a canonical id
        # under another provider (alibaba/qwen4-max) that OpenRouter's id (qwen/qwen4-max) never equals.
        def copy(models: dict) -> etl.ModelsDevIndex:
            return etl.index_modelsdev(etl.parse_modelsdev_catalog({"openrouter": {"models": models}}))

        index = copy({"qwen/qwen4-max": {"name": "Qwen: Qwen4 Max", "release_date": "2026-11-16", "open_weights": True}})
        entry, route = index.lookup(_lookup("qwen/qwen4-max", "qwen", "Qwen: Qwen4 Max"))
        assert route == "mirror"
        assert entry is not None and entry["release_date"] == "2026-11-16"
        ling = etl.parse_openrouter_record(_record("inclusionai/ling-3.2-flash"))
        assert ling is not None
        index = copy({"inclusionai/ling-3.2-flash": {"name": "InclusionAI: Ling 3.2 Flash", "release_date": "2026-11-25", "open_weights": False}})
        assert etl.join_modelsdev(ling, index) == "mirror"
        assert ling["release_date"] == "2026-11-25" and ling["provenance"]["release_date"] == ["modelsdev"]

    def test_a_variant_finds_its_own_entry_in_the_copy(self) -> None:
        catalog = {
            "openrouter": {
                "models": {"liquid/lfm-3-1.7b": {"name": "LiquidAI: LFM3-1.7B", "release_date": "2026-11-06"}, "liquid/lfm-3-1.7b:free": {"name": "LiquidAI: LFM3-1.7B (free)", "release_date": "2026-11-20"}}
            }
        }
        index = etl.index_modelsdev(etl.parse_modelsdev_catalog(catalog))
        free, route = index.lookup(_lookup("liquid/lfm-3-1.7b:free", "liquid", "LiquidAI: LFM3-1.7B (free)", "liquid/lfm-3-1.7b"))
        base, base_route = index.lookup(_lookup("liquid/lfm-3-1.7b", "liquid", "LiquidAI: LFM3-1.7B"))
        assert route == base_route == "mirror"
        assert free is not None and base is not None
        assert (free["id"], free["release_date"]) == ("liquid/lfm-3-1.7b:free", "2026-11-20")
        assert (base["id"], base["release_date"]) == ("liquid/lfm-3-1.7b", "2026-11-06")

    def test_a_canonical_id_filed_under_another_provider_joins_by_its_slug(self) -> None:
        # OpenRouter files the model under qwen/, models.dev under alibaba/: the slug after the provider is the same.
        def catalog(gateway_date: str) -> dict:
            return {
                "alibaba": {"models": {"qwen3.7-max": {"name": "Qwen3.7 Max", "canonical_model_id": "alibaba/qwen3.7-max", "release_date": "2026-10-01", "open_weights": True}}},
                "llmgateway": {"models": {"qwen3.7-max": {"name": "Qwen3.7 Max", "canonical_model_id": "alibaba/qwen3.7-max", "release_date": gateway_date}}},
            }

        row = _lookup("qwen/qwen3.7-max", "qwen", "Qwen: Qwen3.7 Max")
        entry, route = etl.index_modelsdev(etl.parse_modelsdev_catalog(catalog("2026-10-01"))).lookup(row)
        assert route == "slug"
        assert entry is not None and entry["release_date"] == "2026-10-01" and entry["open_weights"] is True
        # The two providers disagree on the date: nothing is taken.
        assert etl.index_modelsdev(etl.parse_modelsdev_catalog(catalog("2026-09-01"))).lookup(row) == (None, "ambiguous")

    def test_the_same_name_under_any_provider_joins_when_every_entry_agrees(self) -> None:
        def catalog(extra: dict) -> dict:
            return {
                "kilo": {"models": {"openai/gpt-6.2-astra-pro": {"name": "OpenAI: GPT-6.2 Astra Pro", "release_date": "2026-11-17"}}},
                "nano-gpt": {"models": {"openai/gpt-6.2-astra-pro": {"name": "OpenAI: GPT-6.2 Astra Pro", "release_date": "2026-11-17", "open_weights": False}}},
                **extra,
            }

        row = _lookup("openai/gpt-6.2-astra-pro", "openai", "OpenAI: GPT-6.2 Astra Pro")
        entry, route = etl.index_modelsdev(etl.parse_modelsdev_catalog(catalog({}))).lookup(row)
        assert route == "name"
        assert entry is not None and entry["provider"] == "nano-gpt"  # an entry that says whether the weights are open
        entry, route = etl.index_modelsdev(
            etl.parse_modelsdev_catalog(catalog({"openrouter": {"models": {"openai/gpt-6.2-astra-pro": {"name": "OpenAI: GPT-6.2 Astra Pro", "release_date": "2026-11-17"}}}}))
        ).lookup(row)
        assert route == "mirror"  # the copy of OpenRouter's listing is found first
        assert entry is not None and entry["provider"] == "openrouter"
        disagreeing = {
            "kilo": {"models": {"x": {"name": "GPT-6.2 Astra Pro", "release_date": "2026-11-17", "open_weights": True}}},
            "nano-gpt": {"models": {"y": {"name": "GPT-6.2 Astra Pro", "release_date": "2026-11-17", "open_weights": False}}},
        }
        assert etl.index_modelsdev(etl.parse_modelsdev_catalog(disagreeing)).lookup(_lookup("openai/gpt-6.2-astra-pro", "openai", "GPT-6.2 Astra Pro")) == (None, "ambiguous")

    def test_a_name_too_common_to_mean_one_model_joins_nothing_across_providers(self) -> None:
        catalog = {"acme": {"models": {"auto": {"name": "Auto", "release_date": "2026-01-01", "open_weights": True}}}, "acme2": {"models": {"fusion": {"name": "Fusion", "release_date": "2026-01-01"}}}}
        index = etl.index_modelsdev(etl.parse_modelsdev_catalog(catalog))
        assert index.lookup(_lookup("openrouter/auto", "openrouter", "OpenRouter: Auto")) == (None, "none")
        assert index.lookup(_lookup("other/fusion", "other", "Other: Fusion")) == (None, "none")


# --- Arena -----------------------------------------------------------------------------------------------------


class TestArenaPages:
    def test_a_page_gives_its_rows_of_the_category_with_numbers_as_numbers(self) -> None:
        rows = etl.parse_arena_page(_load("arena_text_overall.json"), "overall")
        assert len(rows) == 12
        first = rows[0]
        assert first["model_name"] == "Gemini 4 Carbon (High)"
        assert (first["rating"], first["vote_count"], first["rank"]) == (1538.8733656178997, 4255, 1)
        assert first["organization"] == "google" and first["license"] == "Proprietary"
        assert first["leaderboard_publish_date"] == "2026-11-22"

    def test_only_the_requested_category_is_kept_and_rows_without_a_rating_are_dropped(self) -> None:
        page = {
            "rows": [
                {"row": {"model_name": "A", "category": "overall", "rating": 1400.0, "vote_count": 10.0, "rank": 1.0, "leaderboard_publish_date": "2026-11-22"}},
                {"row": {"model_name": "B", "category": "coding", "rating": 1400.0, "vote_count": 10.0, "rank": 1.0}},
                {"row": {"model_name": "C", "category": "overall", "rank": 2.0}},
                {"row": "not a dict"},
                "not an item",
            ]
        }
        assert [row["model_name"] for row in etl.parse_arena_page(page, "overall")] == ["A"]

    def test_an_empty_or_broken_page_gives_no_rows(self) -> None:
        assert etl.parse_arena_page({"rows": []}, "overall") == []
        assert etl.parse_arena_page({}, "overall") == []
        assert etl.parse_arena_page(None, "overall") == []

    def test_the_image_board_comes_from_the_same_parser(self) -> None:
        rows = etl.parse_arena_page(_load("arena_text_to_image.json"), "overall")
        assert len(rows) == 7
        assert rows[0]["model_name"] == "GPT-Image-2.5 Sunburst"
        assert (rows[0]["rating"], rows[0]["vote_count"], rows[0]["rank"]) == (1429.671621399849, 83564, 1)
        assert {row["leaderboard_publish_date"] for row in rows} == {"2026-11-29"}


class TestArenaJoin:
    def test_the_base_record_takes_the_rating_of_its_batch_twin(self) -> None:
        rows = _text_rows_with_arena()
        base = _row(rows, "google/gemini-4-neon")
        assert base["arena"] is not None
        assert base["arena"]["overall"] == {"rating": 1522.8896905416118, "votes": 5611, "rank": 3, "model_name": "Gemini 4 Neon (High)"}
        assert {category: entry["rank"] for category, entry in base["arena"].items()} == {"overall": 3, "coding": 2, "math": 2}
        assert _row(rows, "google/gemini-4-neon:batch")["arena"] is None

    def test_when_the_board_lists_a_model_twice_the_most_voted_entry_wins(self) -> None:
        arena = _row(_text_rows_with_arena(), "anthropic/claude-opus-4.6")["arena"]
        assert arena is not None
        assert (arena["overall"]["model_name"], arena["overall"]["votes"], arena["overall"]["rank"]) == ("Claude Opus 4.6", 88895, 12)

    def test_a_name_with_the_vendor_in_front_joins_through_the_slug(self) -> None:
        arena = _row(_text_rows_with_arena(), "nvidia/nemotron-3-ultra-550b-a55b")["arena"]
        assert arena is not None and arena["overall"]["model_name"] == "NVIDIA-Nemotron-3-Ultra-550B-A55B (NVFP4)"

    def test_a_model_the_board_does_not_name_gets_no_arena(self) -> None:
        rows = _text_rows_with_arena()
        assert _row(rows, "openai/gpt-4.1")["arena"] is None
        assert _row(rows, "openrouter/auto")["arena"] is None
        assert _row(rows, "~google/gemini-neon-latest")["arena"] is None  # the alias has a name of its own

    def test_coverage_is_counted_per_board(self) -> None:
        index = etl.index_modelsdev(etl.parse_modelsdev_catalog(_load("model_leaderboard_modelsdev.json")))
        coverage = etl.join_arena(etl.build_text_rows(_records(), index), _arena_text())
        assert coverage == {"arena_overall_rows": 12, "arena_overall_matched": 6, "arena_coding_rows": 6, "arena_coding_matched": 4, "arena_math_rows": 5, "arena_math_matched": 3}

    # --- a name the Arena writes otherwise than OpenRouter ------------------------------------------------------

    def test_a_name_with_preview_or_beta_joins_its_model(self) -> None:
        rows = etl.parse_openrouter_records([_raw("x-ai/grok-4.20", "SpaceXSI: Grok 4.20"), _raw("qwen/qwen3.7-max", "Qwen: Qwen3.7 Max")])
        coverage = etl.join_arena(rows, {"overall": [_entry("Grok 4.20 Beta (Reasoning, 0309)", rank=54, votes=900), _entry("Qwen3.7-Max-Preview", rank=29, votes=500)]})
        assert coverage == {"arena_overall_rows": 2, "arena_overall_matched": 2}
        assert _row(rows, "x-ai/grok-4.20")["arena"]["overall"]["model_name"] == "Grok 4.20 Beta (Reasoning, 0309)"
        assert _row(rows, "qwen/qwen3.7-max")["arena"]["overall"]["rank"] == 29

    def test_a_dated_variant_joins_the_name_the_arena_writes_without_the_date(self) -> None:
        rows = etl.parse_openrouter_records([_raw("mistralai/mistral-large-2512", "Mistral: Mistral Large 3 2512"), _raw("deepseek/deepseek-v4.1-flash", "DeepSeek: DeepSeek V4.1 Flash")])
        etl.join_arena(rows, {"overall": [_entry("Mistral Large 3", rank=100), _entry("DeepSeek-V4.1-Flash-20260910 (Max)", rank=42)]})
        assert _row(rows, "mistralai/mistral-large-2512")["arena"]["overall"]["model_name"] == "Mistral Large 3"
        assert _row(rows, "deepseek/deepseek-v4.1-flash")["arena"]["overall"]["model_name"] == "DeepSeek-V4.1-Flash-20260910 (Max)"

    def test_the_name_as_it_is_wins_over_the_loose_one(self) -> None:
        rows = etl.parse_openrouter_records(
            [_raw("google/gemini-3-pro-image", "Google: Gemini 3 Pro Image", images=True), _raw("google/gemini-3-pro-image-preview", "Google: Gemini 3 Pro Image Preview", images=True)]
        )
        etl.join_arena(rows, {"overall": [_entry("Gemini 3 Pro Image Preview (nano-banana-pro)", rank=22), _entry("Gemini 3 Pro Image (nano-banana-pro, 2K)", rank=20)]})
        assert _row(rows, "google/gemini-3-pro-image-preview")["arena"]["overall"]["rank"] == 22
        assert _row(rows, "google/gemini-3-pro-image")["arena"]["overall"]["rank"] == 20

    def test_between_two_dated_variants_the_one_without_a_date_is_kept(self) -> None:
        rows = etl.parse_openrouter_records([_raw("deepseek/deepseek-v4.1-flash-1017", "DeepSeek: DeepSeek V4.1 Flash 1017"), _raw("deepseek/deepseek-v4.1-flash", "DeepSeek: DeepSeek V4.1 Flash")])
        etl.join_arena(rows, {"overall": [_entry("DeepSeek-V4.1-Flash-20260910 (Max)", rank=42)]})
        assert _row(rows, "deepseek/deepseek-v4.1-flash")["arena"] is not None
        assert _row(rows, "deepseek/deepseek-v4.1-flash-1017")["arena"] is None

    def test_when_two_entries_name_one_model_the_one_with_more_votes_is_kept(self) -> None:
        rows = etl.parse_openrouter_records([_raw("x-ai/grok-4.20", "SpaceXSI: Grok 4.20")])
        coverage = etl.join_arena(rows, {"overall": [_entry("Grok 4.20 Beta (Reasoning, 0309)", rank=54, votes=900), _entry("Grok 4.20 Beta", rank=69, votes=120)]})
        assert coverage["arena_overall_matched"] == 2  # both name a model of OpenRouter
        arena = _row(rows, "x-ai/grok-4.20")["arena"]
        assert arena is not None and (arena["overall"]["model_name"], arena["overall"]["votes"]) == ("Grok 4.20 Beta (Reasoning, 0309)", 900)

    def test_scores_find_the_same_models(self) -> None:
        rows = etl.parse_openrouter_records([_raw("x-ai/grok-4.20", "SpaceXSI: Grok 4.20")])
        scores = etl.build_scores({"overall": [_entry("Grok 4.20 Multi-Agent Beta (0309)", rank=55), _entry("ERNIE 5.1", rank=38)]}, rows)  # no multi-agent, no ERNIE at OpenRouter
        assert [(score["model"], score["openrouter_id"]) for score in scores] == [("ERNIE 5.1", None), ("Grok 4.20 Multi-Agent Beta (0309)", None)]


class TestTheNamesStillJoin:
    """The rules that join the names of the Arena with those of OpenRouter are kept by hand (T-328).

    ``arena_page_*`` hold the first pages of the four boards and the catalog as the sources answered them on
    2026-12-02, and ``arena_page_joined_pairs.json`` the pairs the rules made then. When a change to the rules
    leaves a name of the record without its model, or gives it another one, the test fails with the names: the rule
    is wrong, or the change is wanted and the pairs are recorded again (capture the five answers, cut them to the
    fields the parser reads, run the join, write the file).
    """

    CAPTURED = "2026-12-02"

    @staticmethod
    def _pairs() -> dict:
        return _load("arena_page_joined_pairs.json")

    @staticmethod
    def _index(images: bool) -> dict:
        flag = "_makes_images" if images else "_is_text"
        return etl._index_by_key([row for row in etl.parse_openrouter_records(_load("arena_page_openrouter_catalog.json")["data"]) if row[flag]])

    def _lost(self, now: dict[str, dict | None], recorded: dict[str, str]) -> dict[str, str]:
        """The recorded pairs the rules no longer make: a name that joins nothing, or another model than before."""
        return {name: ("nothing" if now.get(name) is None else f"{now[name]['id']} instead of {recorded[name]}") for name in recorded if now.get(name) is None or now[name]["id"] != recorded[name]}

    def test_the_record_was_made_by_the_rules_and_names_the_day(self) -> None:
        pairs = self._pairs()
        assert pairs.pop("captured") == self.CAPTURED
        assert set(pairs) == {"overall", "coding", "math", "image"}
        assert [len(pairs[board]) for board in ("overall", "coding", "math", "image")] == [84, 85, 86, 35]  # the rates the floors of the ETL were set under

    @pytest.mark.parametrize("category", ["overall", "coding", "math"])
    def test_every_name_of_a_text_board_that_joined_a_model_still_joins_the_same_one(self, category: str) -> None:
        recorded = self._pairs()[category]
        index = self._index(images=False)
        now = {entry["model_name"]: etl._find(index, entry["model_name"]) for entry in etl.parse_arena_page(_load(f"arena_page_text_{category}.json"), category)}
        lost = self._lost(now, recorded)
        assert not lost, f"the names of the {category} board no longer join as on {self.CAPTURED}: {lost}"

    def test_every_name_of_the_image_board_that_joined_a_model_still_joins_the_same_one(self) -> None:
        recorded = self._pairs()["image"]
        index = self._index(images=True)
        now = {entry["model_name"]: etl._find(index, entry["model_name"], entry["organization"]) for entry in etl.parse_arena_page(_load("arena_page_image_overall.json"), "overall")}
        lost = self._lost(now, recorded)
        assert not lost, f"the names of the image board no longer join as on {self.CAPTURED}: {lost}"

    def test_a_name_that_joined_nothing_then_is_free_to_join_from_now_on(self) -> None:
        """The record holds the pairs, not the whole board: what joined nothing is not held to join nothing."""
        index = self._index(images=False)
        for category in ("overall", "coding", "math"):
            names = {entry["model_name"] for entry in etl.parse_arena_page(_load(f"arena_page_text_{category}.json"), category)}
            assert set(self._pairs()[category]) <= names
            assert all(etl._find(index, name) is not None for name in self._pairs()[category])

    def test_a_rule_that_loses_one_name_fails_with_that_name(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """The test is worth what it catches: one name that joins nothing from now on is named in the failure."""
        real = etl._arena_keys

        def forget_grok(model_name: object, organization: object = None) -> list[str]:
            return [] if "Grok" in str(model_name) else real(model_name, organization)

        monkeypatch.setattr(etl, "_arena_keys", forget_grok)
        recorded = self._pairs()["overall"]
        index = self._index(images=False)
        now = {entry["model_name"]: etl._find(index, entry["model_name"]) for entry in etl.parse_arena_page(_load("arena_page_text_overall.json"), "overall")}
        lost = self._lost(now, recorded)
        assert lost and all(target == "nothing" for target in lost.values()) and any("Grok" in name for name in lost)


class TestImageBoard:
    def test_the_board_keeps_its_order_and_joins_the_price_per_image_by_name(self) -> None:
        rows = etl.parse_openrouter_records(_records())
        board = etl.build_image_board(etl.parse_arena_page(_load("arena_text_to_image.json"), "overall"), rows)
        assert [(entry["rank"], entry["model_name"], entry["price_per_image"], entry["openrouter_id"]) for entry in board] == [
            (1, "GPT-Image-2.5 Sunburst", None, "openai/gpt-image-2.5-sunburst"),  # billed per token
            (2, "GPT-Image-2.6 Sunburst (Medium)", None, "openai/gpt-image-2.6-sunburst"),
            (5, "MAI-Image-2.7", None, "microsoft/mai-image-2.7"),
            (8, "Grok Imagine Image 2.0", 0.01, "x-ai/grok-imagine-image-2.0"),
            (11, "Seedream 5.5", 0.008, "bytedance-seed/seedream-5-5"),
            (19, "Seedream 5.0 Pro", 0.003, "bytedance-seed/seedream-5-0-pro"),
            (33, "FLUX.2 [max]", None, None),  # OpenRouter does not route it
        ]
        assert board[0]["leaderboard_publish_date"] == "2026-11-29"
        assert board[0]["organization"] == "openai" and board[0]["license"] == "Proprietary"

    def test_a_model_that_makes_no_image_is_never_joined(self) -> None:
        rows = etl.parse_openrouter_records(_records())  # holds "Google: Gemini 4 Neon"
        board = etl.build_image_board(
            [{"model_name": "Gemini 4 Neon", "organization": "google", "license": "Proprietary", "rating": 1300.0, "vote_count": 5, "rank": 1, "leaderboard_publish_date": "2026-11-29"}], rows
        )
        assert board[0]["openrouter_id"] is None and board[0]["price_per_image"] is None

    def test_a_model_that_answers_text_and_images_joins_with_the_price_it_is_billed_by(self) -> None:
        # "Nano Banana Pro (Gemini 3 Pro Image)" makes images and is billed per token: it joins and has no price per image.
        rows = etl.parse_openrouter_records(_records())
        board = etl.build_image_board(
            [{"model_name": "Nano Banana Pro (Gemini 3 Pro Image)", "organization": "google", "license": "Proprietary", "rating": 1300.0, "vote_count": 5, "rank": 1, "leaderboard_publish_date": "2026-11-29"}],
            rows,
        )
        assert (board[0]["openrouter_id"], board[0]["price_per_image"]) == ("google/gemini-3-pro-image", None)

    def test_on_the_image_board_the_variant_in_square_brackets_stays(self) -> None:
        # «FLUX.2 [max] [bfl]»: the first bracket names the variant, the last repeats the organization. It is not
        # looked up without them, so «FLUX.2 [dev]» never joins a plain FLUX.2; a mode in parentheses still goes.
        rows = etl.parse_openrouter_records(
            [
                _raw("black-forest-labs/flux.2", "Black Forest Labs: FLUX.2", images=True),
                _raw("black-forest-labs/flux.2-max", "Black Forest Labs: FLUX.2 Max", images=True),
                _raw("black-forest-labs/flux.2-klein-4b", "Black Forest Labs: FLUX.2 Klein 4B", images=True),
                _raw("qwen/qwen-image-3-pro", "Qwen: Qwen Image 3 Pro", images=True, pricing={"image": "0.003", "prompt": "0"}),
                _raw("google/gemini-2.5-flash-image", "Google: Nano Banana (Gemini 2.5 Flash Image)", images=True),
            ]
        )
        board = etl.build_image_board(
            [
                _entry("Qwen-Image-3.0-Pro", rank=16, organization="alibaba", leaderboard_publish_date="2026-11-29"),
                _entry("Gemini 2.5 Flash Image Preview (nano-banana)", rank=40, organization="google", leaderboard_publish_date="2026-11-29"),
                _entry("FLUX.2 [max] [bfl]", rank=33, organization="bfl", leaderboard_publish_date="2026-11-29"),
                _entry("FLUX.2 [dev] [bfl]", rank=43, organization="bfl", leaderboard_publish_date="2026-11-29"),
                _entry("FLUX.2 [klein] 4B [bfl]", rank=68, organization="bfl", leaderboard_publish_date="2026-11-29"),
            ],
            rows,
        )
        assert [(entry["model_name"], entry["openrouter_id"], entry["price_per_image"]) for entry in board] == [
            ("Qwen-Image-3.0-Pro", "qwen/qwen-image-3-pro", 0.003),
            ("FLUX.2 [max] [bfl]", "black-forest-labs/flux.2-max", None),
            ("Gemini 2.5 Flash Image Preview (nano-banana)", "google/gemini-2.5-flash-image", None),
            ("FLUX.2 [dev] [bfl]", None, None),  # OpenRouter does not route it, and it is not the plain FLUX.2
            ("FLUX.2 [klein] 4B [bfl]", "black-forest-labs/flux.2-klein-4b", None),
        ]


class TestScoresFile:
    def test_scores_merge_the_three_boards_by_name(self) -> None:
        scores = etl.build_scores(_arena_text(), _text_rows_with_arena())
        assert len(scores) == 14  # 12 on the overall board, one on coding only, one on math only
        assert [(entry["rank"], entry["model"]) for entry in scores[:3]] == [(1, "Gemini 4 Carbon (High)"), (2, "Gemini 4 Argon (High)"), (3, "Gemini 4 Neon (High)")]
        assert [(entry["rank"], entry["model"]) for entry in scores[-2:]] == [(None, "Claude Fable 5.1 (Max)"), (None, "Claude Opus 5.5 (High)")]  # not on the overall board, so no overall rank; by name
        neon = scores[2]
        assert (neon["rating"], neon["votes"], neon["organization"], neon["license"]) == (1522.8896905416118, 5611, "google", "Proprietary")
        assert neon["openrouter_id"] == "google/gemini-4-neon"
        assert {category: entry["rank"] for category, entry in neon["categories"].items()} == {"overall": 3, "coding": 2, "math": 2}
        assert neon["leaderboard_publish_date"] == "2026-11-22"

    def test_a_model_without_an_openrouter_row_keeps_its_place_and_no_id(self) -> None:
        scores = etl.build_scores({"overall": _arena_text()["overall"]}, _text_rows_with_arena())
        carbon = scores[0]
        assert carbon["openrouter_id"] is None
        assert carbon["categories"] == {"overall": {"rating": 1538.8733656178997, "votes": 4255, "rank": 1, "model_name": "Gemini 4 Carbon (High)"}}

    def test_the_file_ends_with_the_models_that_are_not_on_the_overall_board(self) -> None:
        arena = _arena_text()
        scores = etl.build_scores({"overall": arena["overall"], "math": arena["math"]}, _text_rows_with_arena())
        assert len(scores) == 13
        last = scores[-1]
        assert last["model"] == "Claude Fable 5.1 (Max)"
        assert (last["rank"], last["rating"], last["votes"]) == (None, None, None)
        assert last["categories"]["math"]["rank"] == 3


# --- envelopes -------------------------------------------------------------------------------------------------


class TestEnvelopes:
    def test_the_leaderboard_validates_and_names_its_sources(self) -> None:
        rows = _text_rows_with_arena()
        envelope = etl.build_leaderboard_envelope(rows, ["openrouter", "modelsdev", "lmarena"], {"text_rows": len(rows)}, "2026-12-01T18:00:00+00:00")
        validated = ModelLeaderboardEnvelopeModel.model_validate(envelope)
        assert validated.count == 15 == len(validated.models)
        assert (envelope["source"], envelope["fetched_at"]) == ("model_leaderboard", "2026-12-01T18:00:00+00:00")
        assert set(envelope["sources"]) == {"openrouter", "modelsdev", "lmarena"}
        assert envelope["sources"]["lmarena"]["licence"] == "CC BY 4.0"
        assert envelope["stats"] == {"text_rows": 15}

    def test_the_rows_are_the_first_list_of_the_file(self) -> None:
        # The data-freshness watcher dates a file by its first list-valued key.
        envelope = etl.build_leaderboard_envelope(_text_rows_with_arena(), ["openrouter", "modelsdev", "lmarena"], {}, "2026-12-01T18:00:00+00:00")
        assert [key for key, value in envelope.items() if isinstance(value, list)] == ["models"]
        assert not any(key.startswith("_") for row in envelope["models"] for key in row)

    def test_the_envelope_refuses_what_does_not_hold(self) -> None:
        rows = _text_rows_with_arena()
        with pytest.raises(ValidationError, match="provenance"):
            etl.build_leaderboard_envelope(rows, ["openrouter"], {}, "2026-12-01T18:00:00+00:00")  # the rows name models.dev and lmarena
        with pytest.raises(ValidationError, match="twice"):
            etl.build_leaderboard_envelope([*rows, dict(rows[0])], ["openrouter", "modelsdev", "lmarena"], {}, "2026-12-01T18:00:00+00:00")
        with pytest.raises(ValidationError):
            ModelLeaderboardRowModel.model_validate({**rows[0], "context_length": 0})

    def test_rows_validate(self) -> None:
        rows = _text_rows_with_arena()
        ModelLeaderboardRowModel.model_validate(etl.public_row(_row(rows, "anthropic/claude-fable-5.2")))
        ModelLeaderboardRowModel.model_validate(etl.public_row(_row(rows, "openrouter/auto")))


# --- run() -----------------------------------------------------------------------------------------------------


class TestRun:
    def test_every_source_answers_and_the_three_files_are_written(self, data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        _install(monkeypatch, _good_answers(), data_dir)
        assert etl.run() == 0
        assert sorted(path.name for path in data_dir.iterdir()) == ["arena_image_latest.json", "llm_leaderboard.json", "model_leaderboard_latest.json", "model_leaderboard_modelsdev_cache.json"]
        leaderboard = ModelLeaderboardEnvelopeModel.model_validate(_read(data_dir / "model_leaderboard_latest.json"))
        assert leaderboard.count == 15
        assert leaderboard.stats == {
            "openrouter_records": 22,
            "dropped_without_id": 1,
            "dropped_not_text": 6,
            "text_rows": 15,
            "modelsdev_entries": 11,
            "modelsdev_reused": 0,
            "modelsdev_joined": 12,
            "modelsdev_not_joined": 3,
            "modelsdev_route_canonical": 6,
            "modelsdev_route_canonical_variant": 4,
            "modelsdev_route_provider_name": 2,
            "modelsdev_route_ambiguous": 0,
            "modelsdev_route_slug": 0,
            "modelsdev_route_name": 0,
            "modelsdev_route_mirror": 0,
            "arena_overall_rows": 12,
            "arena_overall_matched": 6,
            "arena_coding_rows": 6,
            "arena_coding_matched": 4,
            "arena_math_rows": 5,
            "arena_math_matched": 3,
            "rows_with_intelligence_index": 6,  # the MiniMax M3.1 Flash of the fixture carries one too
            "rows_with_arena": 5,
            "rows_with_price": 14,
            "rows_with_release_date": 12,
            "rows_open_weights": 5,
        }
        scores = LlmLeaderboardEnvelopeModel.model_validate(_read(data_dir / "llm_leaderboard.json"))
        assert scores.count == 14 and scores.leaderboard_publish_date == "2026-11-22" and scores.board_size == 427
        assert set(scores.sources) == {"lmarena", "openrouter"}
        image = ArenaImageEnvelopeModel.model_validate(_read(data_dir / "arena_image_latest.json"))
        assert image.count == 7 and image.leaderboard_publish_date == "2026-11-29" and image.category == "text_to_image"
        assert image.field_sources == {"price_per_image": "openrouter", "openrouter_id": "openrouter"}

    def test_six_requests_politely_spaced_with_the_etl_user_agent(self, data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        fake = _install(monkeypatch, _good_answers(), data_dir)
        etl.run()
        assert len(fake.calls) == 6  # OpenRouter, the image board, models.dev, then the three text boards
        assert all(call["headers"]["User-Agent"] == "watchtower-etl/1.0" for call in fake.calls)
        assert "output_modalities=text%2Cimage" in fake.calls[0]["url"]  # one request covers text and image models
        assert "config=text_to_image" in fake.calls[1]["url"] and "%27overall%27" in fake.calls[1]["url"]
        assert "If-None-Match" not in fake.calls[2]["headers"]  # nothing cached yet
        assert [call["timeout"] for call in fake.calls] == [etl.OPENROUTER_TIMEOUT, etl.ARENA_TIMEOUT, etl.MODELSDEV_TIMEOUT, etl.ARENA_TIMEOUT, etl.ARENA_TIMEOUT, etl.ARENA_TIMEOUT]
        assert etl.ARENA_TIMEOUT >= 60 and etl.MODELSDEV_TIMEOUT >= 30  # a page takes about 20 s and once more than 30
        assert len(fake.sleeps) == 5 and all(0.9 < seconds <= etl.REQUEST_PAUSE for seconds in fake.sleeps)  # the second minus what the request took

    def test_each_request_is_logged_with_its_url_status_size_and_seconds(self, data_dir: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
        _install(monkeypatch, _good_answers(), data_dir)
        with caplog.at_level(logging.INFO):
            etl.run()
        lines = [record.getMessage() for record in caplog.records if "GET " in record.getMessage()]
        assert len(lines) == 6
        assert all(" -> 200 (" in line and " B, " in line and " s)" in line for line in lines)

    def test_openrouter_failing_does_not_stop_the_arena_files(self, data_dir: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
        fake = _install(monkeypatch, _good_answers(openrouter=etl._Reply(500, {}, b"upstream error", 0.2, "")), data_dir)
        with caplog.at_level(logging.INFO):
            assert etl.run() == 0
        assert fake.count("openrouter.ai/api") == 2  # one retry
        assert sorted(path.name for path in data_dir.iterdir()) == ["arena_image_latest.json", "llm_leaderboard.json", "model_leaderboard_modelsdev_cache.json"]
        assert len(_warnings(caplog)) == 1 and "OpenRouter" in _warnings(caplog)[0]
        assert _errors(caplog) == []
        image = _read(data_dir / "arena_image_latest.json")
        assert all(entry["price_per_image"] is None and entry["openrouter_id"] is None for entry in image["models"])
        assert "openrouter" not in image["sources"] and image["field_sources"] == {}

    def test_a_body_that_is_not_json_fails_its_source_only(self, data_dir: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
        fake = _install(monkeypatch, _good_answers(modelsdev=b"<html>not json</html>"), data_dir)
        with caplog.at_level(logging.INFO):
            assert etl.run() == 0
        assert fake.count("models.dev") == 2
        assert len(_warnings(caplog)) == 1 and "models.dev" in _warnings(caplog)[0]
        leaderboard = _read(data_dir / "model_leaderboard_latest.json")
        assert "modelsdev" not in leaderboard["sources"]
        assert all(row["release_date"] is None for row in leaderboard["models"])
        assert not (data_dir / "model_leaderboard_modelsdev_cache.json").exists()

    def test_an_empty_page_is_a_warning_never_an_error(self, data_dir: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
        _install(monkeypatch, _good_answers(image=b'{"rows": [], "num_rows_total": 0}'), data_dir)
        with caplog.at_level(logging.INFO):
            assert etl.run() == 0
        assert len(_warnings(caplog)) == 1 and "text_to_image" in _warnings(caplog)[0]
        assert _errors(caplog) == []
        assert sorted(path.name for path in data_dir.iterdir()) == ["llm_leaderboard.json", "model_leaderboard_latest.json", "model_leaderboard_modelsdev_cache.json"]

    def test_a_4xx_is_asked_once(self, data_dir: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
        fake = _install(monkeypatch, _good_answers(image=etl._Reply(403, {}, b"", 0.1, "")), data_dir)
        with caplog.at_level(logging.INFO):
            assert etl.run() == 0
        assert fake.count("config=text_to_image") == 1
        assert len(_warnings(caplog)) == 1

    def test_a_failed_source_is_logged_by_its_label_its_type_and_its_status_never_by_its_address(self, data_dir: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
        """A WARNING names the source, the type of the error and the HTTP status when there is one: never the address, which may
        carry a credential, and never the message of the error, which repeats it."""
        refused = requests.ConnectionError("Name or service not known for url: https://source.example.test/first-page")
        _install(monkeypatch, _good_answers(coding=refused, image=etl._Reply(403, {}, b"", 0.1, "")), data_dir)
        with caplog.at_level(logging.WARNING):
            assert etl.run() == 0

        assert _warnings(caplog) == [
            f"LMArena {etl.ARENA_IMAGE_CONFIG}/overall: HTTP 403; a 4xx is final, so it is not asked again.",
            f"LMArena {etl.ARENA_TEXT_CONFIG}/coding: failed twice (ConnectionError); the run goes on without what it gives.",
        ]
        assert "source.example.test" not in caplog.text and "Name or service not known" not in caplog.text

    def test_a_timeout_is_asked_again(self, data_dir: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
        fake = _install(monkeypatch, _good_answers(), data_dir)
        answer = fake.__call__
        seen = 0

        def flaky(url: str, **kwargs: object) -> _FakeResponse:
            nonlocal seen
            if "coding" in str((kwargs.get("params") or {}).get("where", "")):
                seen += 1
                if seen == 1:
                    raise requests.Timeout("read timed out")
            return answer(url, **kwargs)  # type: ignore[arg-type]

        monkeypatch.setattr(etl.requests, "get", flaky)
        with caplog.at_level(logging.INFO):
            assert etl.run() == 0
        assert seen == 2
        assert _warnings(caplog) == []
        assert _read(data_dir / "llm_leaderboard.json")["count"] == 14  # coding made it on the second attempt

    def test_a_table_that_hangs_costs_its_budget_once_and_the_next_one_starts_with_its_own(self, data_dir: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
        """T-328: the datasets server hangs often. A table may cost ``ARENA_TABLE_BUDGET`` seconds in all, so a first
        attempt that hangs gets no second one; the next table starts with its budget whole."""
        fake = _install(monkeypatch, _good_answers(), data_dir)
        clock = _Clock()
        monkeypatch.setattr(etl.time, "monotonic", clock.monotonic)
        monkeypatch.setattr(etl.time, "sleep", clock.sleep)
        answer = fake.__call__

        def serving(url: str, **kwargs: object) -> _FakeResponse:
            response = answer(url, **kwargs)  # type: ignore[arg-type]
            where = str((kwargs.get("params") or {}).get("where", ""))
            if "coding" in where:
                clock.now += float(kwargs["timeout"])  # type: ignore[arg-type]
                raise requests.Timeout("read timed out")
            if "math" in where and fake.count("%27math%27") == 1:
                clock.now += 30.0
                return _FakeResponse(503, {}, b"", url)
            return response

        monkeypatch.setattr(etl.requests, "get", serving)
        with caplog.at_level(logging.INFO):
            assert etl.run() == 0
        assert [call["timeout"] for call in fake.calls if "%27coding%27" in call["url"]] == [etl.ARENA_TABLE_BUDGET]  # asked once: the hang used up the budget
        assert [call["timeout"] for call in fake.calls if "%27math%27" in call["url"]] == pytest.approx(
            [etl.ARENA_TABLE_BUDGET, etl.ARENA_TABLE_BUDGET - etl.REQUEST_PAUSE - 30.0 - etl.RETRY_PAUSE]
        )  # its own budget, then what is left: the second between two requests and the pause of the retry come out of it too
        warnings = _warnings(caplog)
        assert len(warnings) == 1 and "coding" in warnings[0] and "failed once (Timeout) and used up the 90 s a table may cost, so it is not asked again" in warnings[0]
        assert _read(data_dir / "llm_leaderboard.json")["count"] == 13  # coding is out, as when a page fails twice

    def test_the_warning_of_a_table_that_hangs_names_the_table_and_never_the_address(self, data_dir: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
        """The WARNING of a table that hangs is read whole (T-410): the table by its label and the type of the error, and neither the address that was asked for nor the message of the
        timeout, which repeats it."""
        address = "https://example.invalid/rows?dataset=boards&key=NOT-A-REAL-KEY"  # made up, and so is its key
        fake = _install(monkeypatch, _good_answers(), data_dir)
        clock = _Clock()
        monkeypatch.setattr(etl, "LMARENA_URL", address)
        monkeypatch.setattr(etl.time, "monotonic", clock.monotonic)
        monkeypatch.setattr(etl.time, "sleep", clock.sleep)
        answer = fake.__call__

        def hanging(url: str, **kwargs: object) -> _FakeResponse:
            if "coding" in str((kwargs.get("params") or {}).get("where", "")):
                clock.now += float(kwargs["timeout"])  # type: ignore[arg-type]
                raise requests.Timeout(f"read timed out for url: {url}")
            return answer(url, **kwargs)  # type: ignore[arg-type]

        monkeypatch.setattr(etl.requests, "get", hanging)
        with caplog.at_level(logging.WARNING):
            assert etl.run() == 0

        assert _warnings(caplog) == [
            f"LMArena {etl.ARENA_TEXT_CONFIG}/coding: failed once (Timeout) and used up the {etl.ARENA_TABLE_BUDGET:.0f} s a table may cost, so it is not asked again; the run goes on without what it gives."
        ]
        assert "example.invalid" not in caplog.text and "NOT-A-REAL-KEY" not in caplog.text and "read timed out" not in caplog.text

    def test_a_board_whose_names_join_nothing_warns_once_and_is_written_all_the_same(self, data_dir: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
        """T-328: live, the sources may write their names otherwise one day. The run says so once per board under its floor."""
        renamed: dict[str, object] = {}
        for needle, name in (("overall", "arena_text_overall.json"), ("image", "arena_text_to_image.json")):
            page = _load(name)
            for item in page["rows"]:
                item["row"]["model_name"] = f"Zyx {item['row']['model_name']}"
            renamed[needle] = json.dumps(page).encode("utf-8")
        _install(monkeypatch, _good_answers(**renamed), data_dir)
        with caplog.at_level(logging.WARNING):
            assert etl.run() == 0
        warnings = _warnings(caplog)
        assert len(warnings) == 2  # overall and the image board; coding (4 of 6) and math (3 of 5) stay over the floor
        assert any("text/overall: only 0 of 12 entries name a model of OpenRouter, under the 40% floor" in warning and "Zyx Claude Opus 4.6" in warning for warning in warnings)
        assert any("text_to_image/overall: only 0 of 7 entries" in warning for warning in warnings)
        assert all(score["openrouter_id"] is None for score in _read(data_dir / "llm_leaderboard.json")["scores"] if score["model"].startswith("Zyx "))
        assert all(model["openrouter_id"] is None for model in _read(data_dir / "arena_image_latest.json")["models"])

    def test_a_page_that_keeps_failing_leaves_its_category_out_with_one_warning(self, data_dir: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
        fake = _install(monkeypatch, _good_answers(math=_dead()), data_dir)
        with caplog.at_level(logging.INFO):
            assert etl.run() == 0
        assert fake.count("%27math%27") == 2
        assert len(_warnings(caplog)) == 1 and "math" in _warnings(caplog)[0]
        leaderboard = _read(data_dir / "model_leaderboard_latest.json")
        assert all(row["arena"] is None or row["arena"]["math"] is None for row in leaderboard["models"])
        assert _read(data_dir / "llm_leaderboard.json")["count"] == 13

    def test_the_arena_boards_failing_keeps_the_leaderboard_without_ratings(self, data_dir: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
        _install(monkeypatch, _good_answers(overall=_dead(), coding=_dead(), math=_dead(), image=_dead()), data_dir)
        with caplog.at_level(logging.INFO):
            assert etl.run() == 0
        assert sorted(path.name for path in data_dir.iterdir()) == ["model_leaderboard_latest.json", "model_leaderboard_modelsdev_cache.json"]
        assert len(_warnings(caplog)) == 4  # one per page
        leaderboard = _read(data_dir / "model_leaderboard_latest.json")
        assert set(leaderboard["sources"]) == {"openrouter", "modelsdev"}
        assert all(row["arena"] is None for row in leaderboard["models"])

    def test_a_whole_source_failing_leaves_the_previous_files_untouched(self, data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        data_dir.mkdir(parents=True)
        for name in ("llm_leaderboard.json", "arena_image_latest.json"):
            (data_dir / name).write_text('{"previous": true}', encoding="utf-8")
        _install(monkeypatch, _good_answers(image=_dead(), overall=_dead(), coding=_dead(), math=_dead()), data_dir)
        assert etl.run() == 0
        assert (data_dir / "llm_leaderboard.json").read_text(encoding="utf-8") == '{"previous": true}'
        assert (data_dir / "arena_image_latest.json").read_text(encoding="utf-8") == '{"previous": true}'
        assert (data_dir / "model_leaderboard_latest.json").exists()

    def test_nothing_written_exits_non_zero(self, data_dir: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
        _install(monkeypatch, _good_answers(openrouter=_dead(), modelsdev=_dead(), overall=_dead(), coding=_dead(), math=_dead(), image=_dead()), data_dir)
        with caplog.at_level(logging.INFO):
            assert etl.run() == 1
        assert data_dir.is_dir() and list(data_dir.iterdir()) == []  # the folder is made, nothing lands in it
        assert len(_warnings(caplog)) == 6 and len(_errors(caplog)) == 1
        with pytest.raises(SystemExit) as excinfo:
            etl.main()
        assert excinfo.value.code == 1

    def test_nothing_read_keeps_the_previous_files_whole_and_exits_non_zero(self, data_dir: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
        """The files a good run wrote stay whole when every source fails afterwards: none is written over, not even the cache, and nothing else lands."""
        _install(monkeypatch, _good_answers(), data_dir)
        assert etl.run() == 0
        before = {path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in data_dir.iterdir()}
        assert sorted(before) == ["arena_image_latest.json", "llm_leaderboard.json", "model_leaderboard_latest.json", "model_leaderboard_modelsdev_cache.json"]

        _install(monkeypatch, _good_answers(openrouter=_dead(), modelsdev=_dead(), overall=_dead(), coding=_dead(), math=_dead(), image=_dead()), data_dir)
        with caplog.at_level(logging.INFO):
            assert etl.run() == 1

        assert {path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in data_dir.iterdir()} == before  # the same files, the same bytes, not rewritten
        assert len(_warnings(caplog)) == 6 and len(_errors(caplog)) == 1 and "Nothing was written" in _errors(caplog)[0]
        with pytest.raises(SystemExit) as excinfo:
            etl.main()
        assert excinfo.value.code == 1
        assert {path.name: path.read_bytes() for path in data_dir.iterdir()} == {name: content for name, (content, _) in before.items()}

    def test_main_exits_zero_when_something_was_written(self, data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        _install(monkeypatch, _good_answers(), data_dir)
        with pytest.raises(SystemExit) as excinfo:
            etl.main()
        assert excinfo.value.code == 0


class TestModelsDevCache:
    def test_a_304_keeps_the_catalog_of_the_previous_run(self, data_dir: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
        fake = _install(monkeypatch, _good_answers(), data_dir)
        with caplog.at_level(logging.INFO):
            etl.run()
            cache = _read(data_dir / "model_leaderboard_modelsdev_cache.json")
            assert cache["etag"] == '"etag-1"' and len(cache["entries"]) == 11
            first = _read(data_dir / "model_leaderboard_latest.json")
            fake.answers[NEEDLES["modelsdev"]] = etl._Reply(304, {}, b"", 0.05, "")
            assert etl.run() == 0
        second = _read(data_dir / "model_leaderboard_latest.json")
        assert [(row["id"], row["release_date"]) for row in first["models"]] == [(row["id"], row["release_date"]) for row in second["models"]]
        assert second["stats"]["modelsdev_reused"] == 1
        assert [call["headers"].get("If-None-Match") for call in fake.calls if "models.dev" in call["url"]] == [None, '"etag-1"']
        assert any("304" in record.getMessage() for record in caplog.records)

    def test_a_304_with_nothing_cached_fails_the_source_once_and_the_rest_is_written(self, data_dir: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
        _install(monkeypatch, _good_answers(modelsdev=etl._Reply(304, {}, b"", 0.05, "")), data_dir)
        with caplog.at_level(logging.INFO):
            assert etl.run() == 0
        assert len(_warnings(caplog)) == 1 and "models.dev" in _warnings(caplog)[0]
        assert "modelsdev" not in _read(data_dir / "model_leaderboard_latest.json")["sources"]

    def test_models_dev_failing_keeps_the_cached_catalog(self, data_dir: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
        fake = _install(monkeypatch, _good_answers(), data_dir)
        etl.run()
        fake.answers[NEEDLES["modelsdev"]] = requests.ConnectionError("name resolution failed")
        with caplog.at_level(logging.INFO):
            assert etl.run() == 0
        assert fake.count("models.dev") == 3  # one the first run, two the second
        assert len(_warnings(caplog)) == 1
        leaderboard = _read(data_dir / "model_leaderboard_latest.json")
        assert leaderboard["stats"]["modelsdev_reused"] == 1
        assert sum(1 for row in leaderboard["models"] if row["release_date"]) == 12

    def test_an_unreadable_cache_is_refetched(self, data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        fake = _install(monkeypatch, _good_answers(), data_dir)
        (data_dir / "model_leaderboard_modelsdev_cache.json").write_text("{not json", encoding="utf-8")
        assert etl.run() == 0
        assert "If-None-Match" not in fake.calls[2]["headers"]


class TestWatcherContract:
    def test_the_watcher_dates_the_files_by_their_rows(self, data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        _install(monkeypatch, _good_answers(), data_dir)
        etl.run()
        assert newest_item_epoch(data_dir / "model_leaderboard_latest.json", "release_date") is not None
        assert newest_item_epoch(data_dir / "model_leaderboard_latest.json", "leaderboard_publish_date") is None  # the leaderboard has no board date
        assert newest_item_epoch(data_dir / "arena_image_latest.json", "leaderboard_publish_date") is not None
        assert newest_item_epoch(data_dir / "llm_leaderboard.json", "leaderboard_publish_date") is not None
