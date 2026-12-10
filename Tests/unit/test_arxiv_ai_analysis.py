"""Render tests for the 🧠 AI trend analysis button of the ArXiv Research tab (T-487).

The tab asks the in-memory detector of ``src/intelligence/ai_engines.py`` on
demand; the LLM client is faked, the data loader is monkeypatched: no key, no
network, no data/ files.
"""

import dash
import dash_bootstrap_components as dbc
from dash import html

from src.intelligence import ai_engines as engines
from src.intelligence.ai_engines import AITrendDetector, ImplementationComplexity, PaperAnalysis
from src.intelligence.llm_client import LLMClient, MockLLMClient
from src.web.dashboard.components import arxiv_research_tab as tab

_ANALYSIS = PaperAnalysis(
    trend_score=0.9,
    complexity=ImplementationComplexity.HIGH,
    key_innovations=["nueva cabeza de atención", "entrenamiento en dos fases"],
    summary="Resumen técnico para un desarrollador.",
    reasoning="El título encaja con la frontera actual de agentes.",
)


def _paper(title, **extra):
    record = {
        "source": "arxiv",
        "id": f"https://arxiv.org/abs/2608.{1000 + len(title)}",
        "link": f"https://arxiv.org/abs/2608.{1000 + len(title)}",
        "title": title,
        "authors": ["Ana"],
        "published": "2026-08-25T00:00:00.000Z",
        "summary": "abstract",
    }
    record.update(extra)
    return record


class _FakeClient(LLMClient):
    """A client with a key, that answers the analysis of the papers it knows and declines the rest."""

    def analyze_text(self, text, prompt, system_message="You are a helpful AI assistant."):
        return "ok"

    def extract_structured_data(self, text, schema, prompt):
        return _ANALYSIS if "Known Paper" in text else None


class _RaisingClient(LLMClient):
    """A client whose structured extraction always fails."""

    def analyze_text(self, text, prompt, system_message=""):
        return "ok"

    def extract_structured_data(self, text, schema, prompt):
        raise RuntimeError("provider offline")


def _patched_data(monkeypatch, papers, source_key="all_arxiv"):
    """Freeze the tab's data sources so tests are hermetic."""
    monkeypatch.setattr(tab, "get_trending_items_map", lambda: {})
    monkeypatch.setattr(tab, "get_all_arxiv_data", lambda: {source_key: papers})


def _walk(node):
    """Yield every node of a Dash component tree (components and raw strings)."""
    yield node
    children = getattr(node, "children", None)
    if children is None:
        return
    if not isinstance(children, (list, tuple)):
        children = [children]
    for child in children:
        yield from _walk(child)


def _texts(layout):
    return [n for n in _walk(layout) if isinstance(n, str)]


def test_layout_holds_the_button_its_hint_and_the_spinner(monkeypatch):
    _patched_data(monkeypatch, [_paper("Known Paper")])
    layout = tab.render_arxiv_research_tab()

    buttons = [n for n in _walk(layout) if getattr(n, "id", None) == tab.ARXIV_AI_BUTTON_ID]
    assert len(buttons) == 1
    spinners = [n for n in _walk(layout) if isinstance(n, dbc.Spinner)]
    assert len(spinners) == 1
    assert getattr(spinners[0].children, "id", None) == tab.ARXIV_AI_OUTPUT_ID  # the spinner wraps the answer
    assert any("categoría abierta" in t for t in _texts(layout))  # the hint says what the button scores


def test_callback_registered_and_idle_on_insertion():
    app = dash.Dash("test-arxiv-ai")
    tab.register_arxiv_callbacks(app)

    entries = [
        e
        for e in app._callback_list
        if f"{tab.ARXIV_AI_OUTPUT_ID}.children" in e["output"]
        and any(r.get("id") == tab.ARXIV_AI_BUTTON_ID and r.get("property") == "n_clicks" for r in e["inputs"])
    ]
    (entry,) = entries
    assert entry["prevent_initial_call"] is True  # nothing runs until the button is clicked
    assert any(r.get("id") == tab.ARXIV_TABS_ID and r.get("property") == "active_tab" for r in entry["state"])  # the open category


def test_click_without_papers_says_so(monkeypatch):
    _patched_data(monkeypatch, [])
    result = tab._arxiv_ai_analysis_update(1, f"{tab.ARXIV_TAB_ID_PREFIX}all_arxiv")
    assert "Sin artículos que analizar en Todos los artículos." in _texts(result)


def test_click_without_a_key_renders_one_quiet_line(monkeypatch):
    """Without an LLM key the factory answers its mock: the button says what ``.env`` needs, never an error."""
    _patched_data(monkeypatch, [_paper("Known Paper")])
    monkeypatch.setattr(tab, "get_llm_client", lambda: MockLLMClient())

    result = tab._arxiv_ai_analysis_update(1, f"{tab.ARXIV_TAB_ID_PREFIX}all_arxiv")

    assert isinstance(result, html.P)  # one quiet line
    texts = _texts(result)
    assert any(".env" in t for t in texts)
    assert any("WATCHTOWER_LLM__OPENAI_API_KEY" in t for t in texts)
    assert not any(isinstance(n, dbc.Alert) and n.color == "danger" for n in _walk(result))


def test_click_with_a_key_renders_the_analysis_card(monkeypatch):
    """With a faked key and the faked detector output the card holds the scored papers, best first."""
    _patched_data(monkeypatch, [_paper("Unknown Paper"), _paper("Known Paper: LLM agents")])
    monkeypatch.setattr(tab, "get_llm_client", lambda: _FakeClient())
    monkeypatch.setattr(engines, "get_llm_client", lambda: _FakeClient())

    result = tab._arxiv_ai_analysis_update(1, f"{tab.ARXIV_TAB_ID_PREFIX}all_arxiv")

    assert isinstance(result, dbc.Card)
    texts = " ".join(_texts(result))
    assert "🧠 Análisis IA de tendencias · Todos los artículos" in texts
    # Best first: the analyzed paper (0.9*0.7 + 0.7*0.3 = 0,84) over the declined one (heuristic 0,50)
    assert texts.index("0,84") < texts.index("0,50")
    assert "Complejidad: High" in texts
    assert "nueva cabeza de atención" in texts
    assert "Resumen técnico para un desarrollador." in texts
    assert "Puntuación heurística: el LLM no analizó este artículo." in texts  # the declined paper says so
    assert texts.index("Known Paper") < texts.index("Unknown Paper")


def test_detector_error_renders_the_error_line_without_what_the_error_says(monkeypatch):
    """The tab's error line: the type alone — never the address or the key the message carried (T-410)."""

    def _exploding_detector():
        raise RuntimeError("request failed: https://api.provider.example/v1 key=sk-secret")

    _patched_data(monkeypatch, [_paper("Known Paper")])
    monkeypatch.setattr(tab, "get_llm_client", lambda: _FakeClient())
    monkeypatch.setattr(tab, "AITrendDetector", _exploding_detector)

    result = tab._arxiv_ai_analysis_update(1, f"{tab.ARXIV_TAB_ID_PREFIX}all_arxiv")

    texts = _texts(result)
    assert any(t.startswith("Error en el análisis IA: RuntimeError") for t in texts)
    joined = " ".join(texts)
    assert "sk-secret" not in joined
    assert "api.provider.example" not in joined
    assert "request failed" not in joined


def test_button_without_clicks_answers_nothing(monkeypatch):
    _patched_data(monkeypatch, [_paper("Known Paper")])
    assert tab._arxiv_ai_analysis_update(None, f"{tab.ARXIV_TAB_ID_PREFIX}all_arxiv") is dash.no_update
    assert tab._arxiv_ai_analysis_update(0, f"{tab.ARXIV_TAB_ID_PREFIX}all_arxiv") is dash.no_update


# --- The detector itself, over the paper dicts the tab loads ---


def test_analyze_papers_sorts_best_first_and_says_what_was_analyzed(monkeypatch):
    monkeypatch.setattr(engines, "get_llm_client", lambda: _FakeClient())
    detector = AITrendDetector()

    results = detector.analyze_papers([_paper("Unknown Paper"), _paper("Known Paper: LLM agents")])

    assert [r["title"] for r in results] == ["Known Paper: LLM agents", "Unknown Paper"]
    assert results[0]["score"] == 0.84 and results[0]["llm_analyzed"] is True  # 0.9*0.7 + 0.7*0.3
    assert results[0]["complexity"] == "High" and "nueva cabeza de atención" in results[0]["key_innovations"]
    assert results[1]["score"] == 0.5 and results[1]["llm_analyzed"] is False and results[1]["summary"] is None


def test_analyze_papers_respects_the_limit(monkeypatch):
    monkeypatch.setattr(engines, "get_llm_client", lambda: _FakeClient())
    detector = AITrendDetector()

    papers = [_paper(f"Known Paper {i}: llm") for i in range(5)]
    results = detector.analyze_papers(papers, limit=3)

    assert len(results) == 3


def test_a_client_that_fails_per_paper_keeps_the_heuristic(monkeypatch):
    """The client answers None on failure: the paper keeps its heuristic score and nothing raises."""
    monkeypatch.setattr(engines, "get_llm_client", lambda: _RaisingClient())
    detector = AITrendDetector()

    results = detector.analyze_papers([_paper("Known Paper: transformers")])

    assert len(results) == 1
    assert results[0]["llm_analyzed"] is False
    assert results[0]["score"] == 0.6  # 0.5 + transformer (the one hot keyword the title hits)


def test_analyze_trend_is_the_score_of_one_paper(monkeypatch):
    monkeypatch.setattr(engines, "get_llm_client", lambda: _FakeClient())
    detector = AITrendDetector()

    assert detector.analyze_trend(_paper("Known Paper: LLM agents")) == 0.84
    assert detector.analyze_trend({"title": ""}) == 0.5  # a paper without a title still scores its heuristic
