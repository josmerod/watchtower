"""Unit tests for the HF daily papers ETL (T-040 — PWC successor, T-058 — CrossRef citations, T-079 — OpenAlex primary, T-259 — the OpenAlex API key)."""

import json
import logging
from datetime import datetime, timedelta, timezone

import pytest
import requests
import tenacity

from src.etl.arxiv import hf_daily_papers_etl as hf_etl
from Tests.etl import etl_log_types_support as s
from Tests.etl.clocks import madrid_clock, utc_clock

FIXED_NOW = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)  # the moment of the tests of the stamps


class _FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


def _item(paper_id="2608.25204", title="A paper", upvotes=10, repo="", stars=None, authors=None, published="2026-08-25T00:00:00.000Z"):
    return {
        "paper": {
            "id": paper_id,
            "title": title,
            "upvotes": upvotes,
            "githubRepo": repo,
            "githubStars": stars,
            "authors": authors or [{"name": "Ana"}, {"name": "Bob"}],
            "publishedAt": published,
            "summary": "abstract text",
            "ai_summary": "ai text",
            "ai_keywords": ["kw1", "kw2"],
        },
        "numComments": 3,
    }


def test_normalization_maps_renderer_fields(monkeypatch):
    monkeypatch.setattr(hf_etl.requests, "get", lambda *a, **kw: _FakeResponse([_item(repo="https://github.com/x/y", stars=42)]))
    records = hf_etl.fetch_daily_papers()
    assert len(records) == 1
    r = records[0]
    assert r["link"] == "https://huggingface.co/papers/2608.25204"
    assert r["id"] == "https://arxiv.org/abs/2608.25204"
    assert r["github_html_url"] == "https://github.com/x/y"
    assert r["github_stars"] == 42
    assert r["authors"] == ["Ana", "Bob"]
    assert r["upvotes"] == 10


def test_sorted_by_upvotes_desc(monkeypatch):
    items = [_item(paper_id="1", upvotes=5), _item(paper_id="2", upvotes=99), _item(paper_id="3", upvotes=42)]
    monkeypatch.setattr(hf_etl.requests, "get", lambda *a, **kw: _FakeResponse(items))
    records = hf_etl.fetch_daily_papers()
    assert [r["upvotes"] for r in records] == [99, 42, 5]


def test_skips_items_without_title_or_id(monkeypatch):
    monkeypatch.setattr(hf_etl.requests, "get", lambda *a, **kw: _FakeResponse([_item(paper_id="", title="x"), _item(paper_id="9", title=""), _item()]))
    assert len(hf_etl.fetch_daily_papers()) == 1


def test_summary_falls_back_to_ai_summary(monkeypatch):
    no_abstract = _item()
    no_abstract["paper"]["summary"] = ""
    monkeypatch.setattr(hf_etl.requests, "get", lambda *a, **kw: _FakeResponse([no_abstract]))
    assert hf_etl.fetch_daily_papers()[0]["summary"] == "ai text"


def test_hf_trending_registered_in_dashboard_config():
    from src.services.data_loader import ARXIV_SOURCES_CONFIG

    assert "hf_trending" in ARXIV_SOURCES_CONFIG
    assert ARXIV_SOURCES_CONFIG["hf_trending"]["name"] == "🔥 HF Trending"


@pytest.mark.parametrize("module_url", ["https://huggingface.co/api/daily_papers"])
def test_endpoint_is_keyless_get(module_url):
    # The URL must stay a plain GET endpoint — no key in the query string
    assert "?" not in module_url
    assert module_url == hf_etl.HF_DAILY_PAPERS_URL


# --- T-058: CrossRef citation enrichment (all tests fixture-based, no network) ---


def _paper(title, upvotes=10, **extra):
    record = {
        "source": "hf_daily_papers",
        "id": f"https://arxiv.org/abs/0000.0000{upvotes}",
        "title": title,
        "upvotes": upvotes,
    }
    record.update(extra)
    return record


def _crossref_item(title, count, doi="10.1000/fake", subtitle=None):
    return {"DOI": doi, "title": [title] if title else [], "subtitle": [subtitle] if subtitle else [], "is-referenced-by-count": count}


def test_title_tokens_strips_stopwords_and_punctuation():
    tokens = hf_etl._title_tokens("VGI-Bench: Probing Visual Intelligence in Video Generation Models!")
    assert "vgi" in tokens and "bench" in tokens
    assert "the" not in tokens and "in" not in tokens and "a" not in tokens


def test_title_match_confidence_short_stored_title_scores_via_containment():
    query = "Optuna: A Next Generation Hyperparameter Optimization Framework"
    stored = "Optuna"
    assert hf_etl.title_match_confidence(query, stored) == 1.0


def test_title_match_confidence_rejects_noise_hit():
    query = "VoiceMem: Streaming Dual-Brain Memory for Real-Time Interaction"
    noise = "Real-time brain state-coupled network-targeted dual-site TMS enhances working memory"
    assert hf_etl.title_match_confidence(query, noise) < hf_etl.CITATION_TITLE_MATCH_THRESHOLD


def test_title_match_confidence_empty_titles():
    assert hf_etl.title_match_confidence("", "Something") == 0.0
    assert hf_etl.title_match_confidence("Something", "") == 0.0


def test_fetch_citation_by_doi_extracts_count(monkeypatch):
    captured = {}

    def fake_get(url, **kwargs):
        captured["url"] = url
        return _FakeResponse({"status": "ok", "message": {"is-referenced-by-count": 8021, "DOI": "10.1145/3292500.3330701"}})

    monkeypatch.setattr(hf_etl.requests, "get", fake_get)
    result = hf_etl.fetch_citation_by_doi("10.1145/3292500.3330701")
    assert result == {"citation_count": 8021, "citation_source": "doi", "citation_doi": "10.1145/3292500.3330701"}
    assert "10.1145%2F3292500.3330701" in captured["url"]
    assert "mailto=" in captured["url"]  # polite pool


def test_fetch_citation_by_title_accepts_strong_match(monkeypatch):
    payload = {
        "status": "ok",
        "message": {
            "items": [
                _crossref_item("Totally unrelated brain paper", 3),
                _crossref_item("Optuna", 8021, doi="10.1145/3292500.3330701"),
            ]
        },
    }
    monkeypatch.setattr(hf_etl.requests, "get", lambda *a, **kw: _FakeResponse(payload))
    result = hf_etl.fetch_citation_by_title("Optuna: A Next Generation Hyperparameter Optimization Framework")
    assert result is not None
    assert result["citation_count"] == 8021
    assert result["citation_source"] == "title"
    assert result["citation_doi"] == "10.1145/3292500.3330701"


def test_fetch_citation_by_title_uses_subtitle_for_matching(monkeypatch):
    # Stored title alone ("VGI-Bench") does not match the query; the subtitle does.
    payload = {"status": "ok", "message": {"items": [_crossref_item("VGI-Bench", 7, subtitle="Probing Visual Intelligence in Video Generation Models")]}}
    monkeypatch.setattr(hf_etl.requests, "get", lambda *a, **kw: _FakeResponse(payload))
    result = hf_etl.fetch_citation_by_title("Probing Visual Intelligence in Video Generation Models")
    assert result == {"citation_count": 7, "citation_source": "title", "citation_doi": "10.1000/fake"}


def test_fetch_citation_by_title_rejects_weak_matches(monkeypatch):
    payload = {"status": "ok", "message": {"items": [_crossref_item("Real-time brain state-coupled network-targeted dual-site TMS enhances working memory", 0)]}}
    monkeypatch.setattr(hf_etl.requests, "get", lambda *a, **kw: _FakeResponse(payload))
    assert hf_etl.fetch_citation_by_title("VoiceMem: Streaming Dual-Brain Memory for Real-Time Interaction") is None


def test_fetch_citation_by_title_handles_bad_payloads(monkeypatch):
    monkeypatch.setattr(hf_etl.requests, "get", lambda *a, **kw: _FakeResponse({"message": {"items": []}}))
    assert hf_etl.fetch_citation_by_title("Whatever") is None
    monkeypatch.setattr(hf_etl.requests, "get", lambda *a, **kw: _FakeResponse({"message": {"items": [_crossref_item("Whatever", "not-an-int")]}}))
    assert hf_etl.fetch_citation_by_title("Whatever") is None


def test_fetch_citation_survives_request_error(monkeypatch):
    def boom(*a, **kw):
        raise hf_etl.requests.RequestException("down")

    monkeypatch.setattr(hf_etl.requests, "get", boom)
    assert hf_etl.fetch_citation_by_doi("10.1/x") is None
    assert hf_etl.fetch_citation_by_title("Whatever") is None
    assert hf_etl.fetch_citation_from_openalex("Whatever Long Enough Title") is None


# --- T-079: OpenAlex citation enrichment (primary source, fixtures only) ---


def _openalex_payload(*results):
    return {"meta": {"count": len(results)}, "results": list(results)}


def _openalex_item(name, cites, doi=None, year=2026):
    return {"display_name": name, "cited_by_count": cites, "doi": doi, "publication_year": year}


def test_fetch_citation_from_openalex_accepts_strong_match(monkeypatch):
    title = "RECAP-Forcing: Retaining Content Appearances for Long Video Generation"
    captured = {}

    def fake_get(url, **kwargs):
        captured["url"] = url
        return _FakeResponse(
            _openalex_payload(
                _openalex_item("Structure Matters: Cognitive Hallucination Mitigation for Long Video Generation", 3, "https://doi.org/10.48550/arxiv.2507.05001"),
                _openalex_item(title, 12, "https://doi.org/10.48550/arxiv.2608.26671"),
            )
        )

    monkeypatch.setattr(hf_etl.requests, "get", fake_get)
    result = hf_etl.fetch_citation_from_openalex(title)
    assert result == {"citation_count": 12, "citation_source": "openalex", "citation_doi": "10.48550/arxiv.2608.26671"}
    assert "filter=title.search:" in captured["url"]
    assert "mailto=" in captured["url"]  # polite pool
    assert "per_page=3" in captured["url"]


def test_fetch_citation_from_openalex_rejects_weak_match(monkeypatch):
    payload = _openalex_payload(_openalex_item("Real-time brain state-coupled network-targeted dual-site TMS enhances working memory", 0))
    monkeypatch.setattr(hf_etl.requests, "get", lambda *a, **kw: _FakeResponse(payload))
    assert hf_etl.fetch_citation_from_openalex("VoiceMem: Streaming Dual-Brain Memory for Real-Time Interaction") is None


def test_fetch_citation_from_openalex_omits_doi_when_absent(monkeypatch):
    title = "Safin-1: Safety from Within through Memory-Native State Evolution"
    monkeypatch.setattr(hf_etl.requests, "get", lambda *a, **kw: _FakeResponse(_openalex_payload(_openalex_item(title, 2))))
    assert hf_etl.fetch_citation_from_openalex(title) == {"citation_count": 2, "citation_source": "openalex"}


def test_fetch_citation_from_openalex_handles_bad_payloads(monkeypatch):
    title = "Whatever Title Here Long Enough To Match"
    monkeypatch.setattr(hf_etl.requests, "get", lambda *a, **kw: _FakeResponse({"results": []}))
    assert hf_etl.fetch_citation_from_openalex(title) is None
    monkeypatch.setattr(hf_etl.requests, "get", lambda *a, **kw: _FakeResponse({"results": [_openalex_item(title, "not-an-int")]}))
    assert hf_etl.fetch_citation_from_openalex(title) is None
    monkeypatch.setattr(hf_etl.requests, "get", lambda *a, **kw: _FakeResponse({"results": [_openalex_item(title, True)]}))
    assert hf_etl.fetch_citation_from_openalex(title) is None  # bools are not counts
    monkeypatch.setattr(hf_etl.requests, "get", lambda *a, **kw: _FakeResponse({"results": "nope"}))
    assert hf_etl.fetch_citation_from_openalex(title) is None
    monkeypatch.setattr(hf_etl.requests, "get", lambda *a, **kw: _FakeResponse(["not", "a", "dict"]))
    assert hf_etl.fetch_citation_from_openalex(title) is None


# --- sidecar cache ---


def test_cache_entry_freshness_by_ttl():
    now = datetime.now(timezone.utc).timestamp()
    fresh = {"citation_count": 5, "checked_at": datetime.now(timezone.utc).isoformat()}
    stale = {"citation_count": 5, "checked_at": (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()}
    assert hf_etl._cache_entry_is_fresh(fresh, now) is True
    assert hf_etl._cache_entry_is_fresh(stale, now) is False
    assert hf_etl._cache_entry_is_fresh({"citation_count": "x", "checked_at": "nope"}, now) is False
    assert hf_etl._cache_entry_is_fresh("garbage", now) is False
    assert hf_etl._cache_entry_is_fresh(None, now) is False


@pytest.mark.parametrize("clock", [madrid_clock(FIXED_NOW), utc_clock(FIXED_NOW)], ids=["a machine in Madrid", "a machine in UTC"])
def test_a_cache_entry_checked_without_its_zone_is_read_as_utc_whatever_the_clock_of_the_machine(monkeypatch, clock):
    """``checked_at`` without a zone is an instant in UTC, as the cache wrote it before its stamps named the zone.

    ``timestamp()`` alone took it in the hour of the machine: in the container the entry was an hour older than it was,
    and one checked half an hour before the end of its life looked past it and was asked for again.
    """
    monkeypatch.setattr(hf_etl, "datetime", clock)
    checked = FIXED_NOW - timedelta(seconds=hf_etl.CITATION_CACHE_TTL_SECONDS) + timedelta(minutes=30)
    entry = {"citation_count": 5, "checked_at": checked.replace(tzinfo=None).isoformat()}

    assert hf_etl._cache_entry_is_fresh(entry, FIXED_NOW.timestamp()) is True
    zoned = {**entry, "checked_at": checked.isoformat()}
    assert hf_etl._cache_entry_is_fresh(zoned, FIXED_NOW.timestamp()) is True  # with its zone, read the same


def test_citation_cache_roundtrip(monkeypatch, tmp_path):
    path = tmp_path / "hf_paper_citations.json"
    monkeypatch.setattr(hf_etl, "citations_cache_path", lambda: str(path))
    assert hf_etl.load_citation_cache() == {}  # missing file

    hf_etl.save_citation_cache({"title:optuna": {"citation_count": 8021, "citation_source": "title", "checked_at": "2026-08-28T00:00:00+00:00"}})
    loaded = hf_etl.load_citation_cache()
    assert loaded["title:optuna"]["citation_count"] == 8021


def test_load_citation_cache_corrupt_file(monkeypatch, tmp_path):
    path = tmp_path / "hf_paper_citations.json"
    path.write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(hf_etl, "citations_cache_path", lambda: str(path))
    assert hf_etl.load_citation_cache() == {}


def test_save_citation_cache_creates_missing_dir(monkeypatch, tmp_path):
    path = tmp_path / "no" / "dir" / "f.json"
    monkeypatch.setattr(hf_etl, "citations_cache_path", lambda: str(path))
    hf_etl.save_citation_cache({"k": {"citation_count": 1}})
    assert path.exists()


def test_save_citation_cache_swallows_os_error(monkeypatch, tmp_path):
    blocker = tmp_path / "blocker"
    blocker.write_text("i am a file", encoding="utf-8")
    monkeypatch.setattr(hf_etl, "citations_cache_path", lambda: str(blocker / "sub" / "f.json"))  # parent is a file -> OSError
    hf_etl.save_citation_cache({"k": {"citation_count": 1}})  # must not raise


# --- enrichment merge ---


def test_enrich_uses_fresh_cache_hit_without_network(monkeypatch):
    record = _paper("Optuna: A Next Generation Hyperparameter Optimization Framework")
    key = hf_etl._citation_cache_key(record)
    now = datetime.now(timezone.utc).timestamp()
    cache = {key: {"citation_count": 8021, "citation_source": "title", "citation_doi": "10.1145/x", "checked_at": datetime.now(timezone.utc).isoformat()}}
    sleeps = []

    def fail_fetch(*a, **kw):
        raise AssertionError("network must not be touched on a cache hit")

    result = hf_etl.enrich_with_citations([record], cache, openalex_fetcher=fail_fetch, doi_fetcher=fail_fetch, title_fetcher=fail_fetch, sleep_fn=sleeps.append, now_ts=now)
    assert record["citation_count"] == 8021
    assert record["citation_source"] == "title"
    assert record["citation_doi"] == "10.1145/x"
    assert result is cache
    assert sleeps == []


def test_enrich_openalex_wins_and_crossref_never_runs():
    record = _paper("DiagEvo: Diagnosis-Guided Self-Evolution via Hierarchical Error Memory", upvotes=7)
    key = hf_etl._citation_cache_key(record)
    sleeps = []

    def fake_openalex(title):
        assert title == record["title"]
        return {"citation_count": 3, "citation_source": "openalex", "citation_doi": "10.48550/arxiv.2608.99999"}

    def title_must_not_run(title):
        raise AssertionError("CrossRef fallback must not run when OpenAlex matches")

    cache = hf_etl.enrich_with_citations([record], {}, openalex_fetcher=fake_openalex, doi_fetcher=None, title_fetcher=title_must_not_run, sleep_fn=sleeps.append)
    assert record["citation_count"] == 3
    assert record["citation_source"] == "openalex"
    assert record["citation_doi"] == "10.48550/arxiv.2608.99999"
    assert cache[key]["citation_source"] == "openalex"  # sidecar entry persisted for the source
    assert cache[key]["checked_at"]
    assert sleeps == []  # single remote call -> no pacing sleep


def test_enrich_falls_back_to_crossref_when_openalex_misses():
    record = _paper("Optuna: A Next Generation Hyperparameter Optimization Framework", upvotes=5)
    key = hf_etl._citation_cache_key(record)  # capture before enrichment adds a citation_doi
    now = datetime.now(timezone.utc).timestamp()
    calls = []
    sleeps = []

    def fake_openalex(title):
        calls.append(("openalex", title))
        return None  # not indexed yet / mismatched

    def fake_crossref_title(title):
        calls.append(("crossref", title))
        return {"citation_count": 42, "citation_source": "title", "citation_doi": "10.1/abc"}

    cache = hf_etl.enrich_with_citations([record], {}, openalex_fetcher=fake_openalex, doi_fetcher=None, title_fetcher=fake_crossref_title, sleep_fn=sleeps.append, now_ts=now)
    assert calls == [("openalex", record["title"]), ("crossref", record["title"])]
    assert sleeps == [hf_etl.CITATION_LOOKUP_DELAY_SECONDS]  # paced between the two remote calls
    assert record["citation_count"] == 42
    assert record["citation_source"] == "title"
    assert cache[key]["citation_count"] == 42
    assert cache[key]["checked_at"]


def test_enrich_paces_between_lookups():
    records = [_paper("Paper One", upvotes=9), _paper("Paper Two", upvotes=8)]
    sleeps = []
    cache = hf_etl.enrich_with_citations(records, {}, openalex_fetcher=lambda t: None, doi_fetcher=None, title_fetcher=lambda t: None, sleep_fn=sleeps.append)
    assert len(sleeps) == 3  # paced before each remote call after the first (2 papers x OpenAlex+CrossRef)
    assert cache == {}


def test_enrich_failure_leaves_field_absent():
    records = [_paper("Paper One", upvotes=9)]
    cache = hf_etl.enrich_with_citations(records, {}, openalex_fetcher=lambda t: None, doi_fetcher=None, title_fetcher=lambda t: None, sleep_fn=lambda s: None)
    assert "citation_count" not in records[0]
    assert "citation_source" not in records[0]
    assert cache == {}


def test_enrich_stale_entry_is_requeried():
    record = _paper("Paper One", upvotes=9)
    key = hf_etl._citation_cache_key(record)
    now = datetime.now(timezone.utc).timestamp()
    stale = {"citation_count": 1, "citation_source": "openalex", "checked_at": (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()}
    calls = []

    def fake_title_fetcher(title):
        calls.append(title)
        return {"citation_count": 99, "citation_source": "title", "citation_doi": "10.1/z"}

    cache = hf_etl.enrich_with_citations([record], {key: stale}, openalex_fetcher=lambda t: None, doi_fetcher=None, title_fetcher=fake_title_fetcher, sleep_fn=lambda s: None, now_ts=now)
    assert calls == [record["title"]]
    assert record["citation_count"] == 99
    assert cache[key]["citation_count"] == 99


def test_enrich_respects_max_papers_and_skips_records_without_key():
    top = _paper("Top Paper", upvotes=100)
    second = _paper("Second Paper", upvotes=90)
    tail = _paper("Tail Paper", upvotes=1)
    calls = []

    def openalex(title):
        calls.append(("openalex", title))
        return None

    def crossref(title):
        calls.append(("crossref", title))
        return None

    cache = hf_etl.enrich_with_citations([top, second, tail], {}, max_papers=2, openalex_fetcher=openalex, doi_fetcher=None, title_fetcher=crossref, sleep_fn=lambda s: None)
    assert calls == [("openalex", top["title"]), ("crossref", top["title"]), ("openalex", second["title"]), ("crossref", second["title"])]  # tail beyond cap is untouched
    assert "citation_count" not in tail
    assert cache == {}


def test_enrich_prefers_doi_when_present():
    record = _paper("Some Title", upvotes=50, doi="10.1234/doi-path")

    def title_must_not_run(title):
        raise AssertionError("title fetcher must not run when a DOI is present")

    def openalex_must_not_run(title):
        raise AssertionError("OpenAlex title search must not run when a DOI is present")

    cache = hf_etl.enrich_with_citations(
        [record], {}, openalex_fetcher=openalex_must_not_run, doi_fetcher=lambda d: {"citation_count": 7, "citation_source": "doi", "citation_doi": d}, title_fetcher=title_must_not_run, sleep_fn=lambda s: None
    )
    assert record["citation_count"] == 7
    assert record["citation_source"] == "doi"
    assert "10.1234/doi-path" in cache


def test_main_merges_citations_into_saved_records(monkeypatch, tmp_path):
    saved = {}
    record = _paper("Optuna: A Next Generation Hyperparameter Optimization Framework", upvotes=10)

    monkeypatch.setattr(hf_etl, "fetch_daily_papers", lambda: [record])
    monkeypatch.setattr(hf_etl, "save_citation_cache", lambda cache: saved.update(cache))
    monkeypatch.setattr(hf_etl, "save_daily_papers", lambda recs: saved.setdefault("records", [dict(r) for r in recs]))
    monkeypatch.setattr(hf_etl, "enrich_with_citations", lambda recs, *a, **kw: recs[0].update(citation_count=15, citation_source="title", citation_doi="10.1/q") or {})

    hf_etl.main()
    assert saved["records"][0]["citation_count"] == 15


def test_main_survives_enrichment_failure(monkeypatch):
    saved = {}

    def broken_enrich(recs, *a, **kw):
        raise RuntimeError("crossref down")

    monkeypatch.setattr(hf_etl, "fetch_daily_papers", lambda: [_paper("X", upvotes=1)])
    monkeypatch.setattr(hf_etl, "enrich_with_citations", broken_enrich)
    monkeypatch.setattr(hf_etl, "save_citation_cache", lambda cache: None)
    monkeypatch.setattr(hf_etl, "save_daily_papers", lambda recs: saved.update(n=len(recs)))

    hf_etl.main()  # must not raise — papers still saved without counts
    assert saved["n"] == 1


def test_a_failed_enrichment_is_logged_by_its_type_never_by_its_message(monkeypatch, caplog):
    """The lookups of the enrichment are requests: their message repeats the address, so the line names the type alone."""

    def broken_enrich(recs, *a, **kw):
        raise requests.ReadTimeout("Read timed out. (read timeout=5) for url: https://source.example.test/works")

    monkeypatch.setattr(hf_etl, "fetch_daily_papers", lambda: [_paper("X", upvotes=1)])
    monkeypatch.setattr(hf_etl, "enrich_with_citations", broken_enrich)
    monkeypatch.setattr(hf_etl, "save_citation_cache", lambda cache: None)
    monkeypatch.setattr(hf_etl, "save_daily_papers", lambda recs: None)

    with caplog.at_level(logging.WARNING, logger="HFDailyPapersETL"):
        hf_etl.main()

    assert [(line.level, line.message) for line in s.loud(caplog, "HFDailyPapersETL")] == [("WARNING", "Citation enrichment failed; saving papers without counts: ReadTimeout")]


# --- T-259: the OpenAlex API key, through the shared helper (fixtures only) ---

OPENALEX_KEY = "oa-key-not-a-real-one"
OPTUNA = "Optuna: A Next Generation Hyperparameter Optimization Framework"


def test_the_openalex_key_reaches_the_lookup_as_a_bearer_header(monkeypatch):
    monkeypatch.setenv("OPENALEX_API_KEY", OPENALEX_KEY)
    captured = []

    def fake_get(url, **kwargs):
        captured.append((url, kwargs))
        return _FakeResponse(_openalex_payload(_openalex_item("Optuna", 8021, "https://doi.org/10.1145/3292500.3330701")))

    monkeypatch.setattr(hf_etl.requests, "get", fake_get)
    result = hf_etl.fetch_citation_from_openalex(OPTUNA)

    assert result["citation_source"] == "openalex"
    ((url, kwargs),) = captured
    assert kwargs["headers"]["Authorization"] == f"Bearer {OPENALEX_KEY}"
    assert "api_key" not in url and OPENALEX_KEY not in url  # one way to send it, and it is not the URL this function logs
    assert "mailto=" in url  # the contact travels as before


def test_without_the_openalex_key_the_lookup_carries_no_authorization(monkeypatch):
    monkeypatch.delenv("OPENALEX_API_KEY", raising=False)
    captured = []

    def fake_get(url, **kwargs):
        captured.append((url, kwargs))
        return _FakeResponse(_openalex_payload(_openalex_item("Optuna", 8021)))

    monkeypatch.setattr(hf_etl.requests, "get", fake_get)
    hf_etl.fetch_citation_from_openalex(OPTUNA)

    ((url, kwargs),) = captured
    assert set(kwargs["headers"]) == {"User-Agent"}  # no Authorization, no key anywhere
    assert "api_key" not in url


def test_the_crossref_fallback_never_carries_the_openalex_key(monkeypatch):
    monkeypatch.setenv("OPENALEX_API_KEY", OPENALEX_KEY)
    calls = []

    def fake_get(url, **kwargs):
        calls.append((url, kwargs))
        if "api.openalex.org" in url:
            return _FakeResponse(_openalex_payload())  # OpenAlex finds nothing: CrossRef answers
        return _FakeResponse({"status": "ok", "message": {"items": [_crossref_item("Optuna", 8021)]}})

    monkeypatch.setattr(hf_etl.requests, "get", fake_get)
    record = _paper(OPTUNA)
    hf_etl.enrich_with_citations([record], {}, openalex_fetcher=hf_etl.fetch_citation_from_openalex, doi_fetcher=hf_etl.fetch_citation_by_doi, title_fetcher=hf_etl.fetch_citation_by_title, sleep_fn=lambda s: None)

    assert record["citation_source"] == "title"  # the fallback to CrossRef stays
    ((openalex_url, openalex_kwargs), (crossref_url, crossref_kwargs)) = calls
    assert "api.openalex.org" in openalex_url and openalex_kwargs["headers"]["Authorization"] == f"Bearer {OPENALEX_KEY}"
    assert "api.crossref.org" in crossref_url and "Authorization" not in crossref_kwargs["headers"]


def test_the_log_line_of_a_failed_lookup_holds_no_key(monkeypatch, caplog):
    """``_openalex_get`` and ``_crossref_get`` log a failed lookup at DEBUG by the type of the error: the address (which
    may carry a key), and the message that repeats it, are not in the line."""
    monkeypatch.setenv("OPENALEX_API_KEY", OPENALEX_KEY)

    def failing_get(url, **kwargs):
        raise hf_etl.requests.RequestException(f"down for {url}")

    monkeypatch.setattr(hf_etl.requests, "get", failing_get)
    with caplog.at_level(logging.DEBUG, logger="HFDailyPapersETL"):
        assert hf_etl.fetch_citation_from_openalex(OPTUNA) is None
        assert hf_etl.fetch_citation_by_title(OPTUNA) is None

    lines = [record.getMessage() for record in caplog.records if record.name == "HFDailyPapersETL" and "lookup failed" in record.getMessage()]
    assert lines == ["OpenAlex lookup failed (RequestException)", "CrossRef lookup failed (RequestException)"]
    assert OPENALEX_KEY not in caplog.text and "down for" not in caplog.text and "api.openalex.org" not in caplog.text


def test_a_429_from_openalex_leaves_the_field_absent_and_tries_crossref(monkeypatch):
    """A rate-limited OpenAlex (429) is today's behaviour, with or without a key: no count from it, and CrossRef is still asked."""
    monkeypatch.setenv("OPENALEX_API_KEY", OPENALEX_KEY)
    asked = []

    def fake_get(url, **kwargs):
        asked.append(url)
        if "api.openalex.org" in url:
            raise hf_etl.requests.HTTPError("429 Client Error: Too Many Requests for url: " + url)
        return _FakeResponse({"status": "ok", "message": {"items": []}})  # CrossRef has nothing either

    monkeypatch.setattr(hf_etl.requests, "get", fake_get)
    record = _paper(OPTUNA)

    cache = hf_etl.enrich_with_citations([record], {}, openalex_fetcher=hf_etl.fetch_citation_from_openalex, doi_fetcher=hf_etl.fetch_citation_by_doi, title_fetcher=hf_etl.fetch_citation_by_title, sleep_fn=lambda s: None)

    assert "citation_count" not in record and "citation_source" not in record
    assert cache == {}
    assert [url.split("/")[2] for url in asked] == ["api.openalex.org", "api.crossref.org"]  # paced between the two, no sleep waited here


# --- T-362 / T-363: a run that reads nothing fails instead of exiting 0 (fixtures only) ---
# Until then a failed request was logged and answered with an empty list, so the @with_retry retries never
# happened and the cycle printed SUCCESS while the source was dead. The project root of every test is tmp_path.

PREVIOUS = b'[{"id": "yesterday"}]\n'  # the feed of the last good run, byte for byte


def _no_wait(monkeypatch):
    """The shared retry policy waits between attempts; not in a test."""
    monkeypatch.setattr(hf_etl.fetch_daily_papers.retry, "wait", tenacity.wait_none())


def _get_answering(monkeypatch, handler):
    """Make ``requests.get`` call ``handler`` and return the list of the attempts."""
    attempts = []

    def get(url, **kwargs):
        attempts.append(url)
        return handler(url, **kwargs)

    monkeypatch.setattr(hf_etl.requests, "get", get)
    return attempts


def _with_previous_files(root):
    """The last good run under the temporary root: the feed and its citation sidecar."""
    folder = root / "data" / "arxiv"
    folder.mkdir(parents=True)
    (folder / hf_etl.CITATION_CACHE_FILENAME).write_bytes(b'{"title:optuna": {"citation_count": 1}}')
    previous = folder / "hf_daily_papers_latest.json"
    previous.write_bytes(PREVIOUS)
    return previous


def _files(root):
    return {path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()}


def test_a_failed_request_fails_the_run_keeps_the_previous_files_and_is_tried_four_times(monkeypatch, tmp_path):
    monkeypatch.setattr(hf_etl, "get_project_root", lambda: str(tmp_path))
    previous = _with_previous_files(tmp_path)
    before = _files(tmp_path)
    _no_wait(monkeypatch)

    def refusing(url, **kwargs):
        raise hf_etl.requests.ConnectionError("connection refused")

    attempts = _get_answering(monkeypatch, refusing)

    with pytest.raises(hf_etl.requests.ConnectionError, match="connection refused"):
        hf_etl.main()

    assert len(attempts) == 4  # 1 + the 3 retries of @with_retry: real now that the error propagates
    assert previous.read_bytes() == PREVIOUS
    assert _files(tmp_path) == before  # neither the feed nor the citation sidecar is touched, no dated copy of a failure


def test_a_failed_request_is_logged_by_its_type_and_status_never_by_its_message(monkeypatch, tmp_path, caplog):
    """The line of a failed request names the type of the error and its HTTP status: its message repeats the address. The
    wrapper of the run names the type alone and prints no traceback, which the raise brings."""
    monkeypatch.setattr(hf_etl, "get_project_root", lambda: str(tmp_path))
    _with_previous_files(tmp_path)
    _no_wait(monkeypatch)
    address = "https://source.example.test/papers"
    _get_answering(monkeypatch, lambda url, **kwargs: (_ for _ in ()).throw(s.http_error(address, status=503)))

    with caplog.at_level(logging.WARNING), pytest.raises(requests.HTTPError):
        hf_etl.main()

    said = s.loud(caplog, "HFDailyPapersETL")
    assert [(line.level, line.message) for line in said] == [("ERROR", "Could not fetch HF daily papers: HTTPError 503")] * 4 + [("ERROR", "HF daily papers ETL failed: HTTPError 503")]
    assert not any(line.traceback for line in said)


@pytest.mark.parametrize("items", [[], [_item(paper_id="", title="x"), _item(paper_id="9", title="")]], ids=["no papers", "papers without an id or a title"])
def test_an_answer_without_papers_fails_the_run_and_keeps_the_previous_files(monkeypatch, tmp_path, items):
    monkeypatch.setattr(hf_etl, "get_project_root", lambda: str(tmp_path))
    previous = _with_previous_files(tmp_path)
    before = _files(tmp_path)
    _no_wait(monkeypatch)
    attempts = _get_answering(monkeypatch, lambda url, **kwargs: _FakeResponse(items))

    with pytest.raises(RuntimeError, match="HF daily papers ETL read nothing"):
        hf_etl.main()

    assert len(attempts) == 1  # a well-formed answer is not retried: there is nothing to wait for
    assert previous.read_bytes() == PREVIOUS
    assert _files(tmp_path) == before


def test_a_source_with_papers_is_saved_as_before(monkeypatch, tmp_path):
    monkeypatch.setattr(hf_etl, "get_project_root", lambda: str(tmp_path))
    monkeypatch.setattr(hf_etl, "enrich_with_citations", lambda records, *args, **kwargs: {})  # no OpenAlex, no CrossRef: not what this test reads
    _get_answering(monkeypatch, lambda url, **kwargs: _FakeResponse([_item(), _item(paper_id="2608.00002", upvotes=99)]))

    hf_etl.main()

    latest = tmp_path / "data" / "arxiv" / "hf_daily_papers_latest.json"
    saved = json.loads(latest.read_text(encoding="utf-8"))
    assert [record["upvotes"] for record in saved] == [99, 10]  # highest community vote first
    (dated,) = [path for path in latest.parent.glob("hf_daily_papers_2*.json")]
    assert json.loads(dated.read_text(encoding="utf-8")) == saved  # the snapshot of the same run
