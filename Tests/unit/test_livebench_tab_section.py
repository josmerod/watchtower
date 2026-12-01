"""Tests for the LiveBench section of the Benchmarks tab.

Renders the section against fixture data (no repo ``data/`` dependency and no
network access).
"""

from unittest.mock import patch

import pytest

from src.web.dashboard.components import benchmarks_tab as tab

FIXTURE_DATA = {
    "source": "livebench.ai",
    "source_url": "https://livebench.ai/",
    "release": "2026-06-25",
    "fetched_at": "2026-08-28T10:33:26+00:00",
    "categories": ["overall", "reasoning", "coding", "agentic_coding"],
    "cost_key": "cost_per_successful_task",
    "models_count": 2,
    "models": [
        {"rank": 1, "model": "Claude Fable 5 Max Effort", "overall": 83.0, "reasoning": 89.7, "coding": 86.0, "agentic_coding": 62.2, "cost_per_successful_task": 1.439},
        {"rank": 2, "model": "GPT-5.6 Sol Max Effort", "overall": 81.0, "reasoning": 91.7, "coding": 83.9, "agentic_coding": 56.2, "cost_per_successful_task": 0.515},
    ],
}


def _component_text(component) -> str:
    """Flatten a Dash component tree into its visible text."""
    texts = []

    def walk(node):
        if isinstance(node, str):
            texts.append(node)
        elif isinstance(node, (list, tuple)):
            for item in node:
                walk(item)
        elif hasattr(node, "children"):
            walk(node.children)
        elif hasattr(node, "value") and isinstance(node.value, str):
            texts.append(node.value)

    walk(component)
    return " ".join(texts)


def _component_ids(component) -> set:
    """Collect every element id present in a Dash component tree."""
    ids = set()

    def walk(node):
        if isinstance(node, (list, tuple)):
            for item in node:
                walk(item)
            return
        # Collect ids even for components without a children prop (e.g. dcc.Dropdown).
        node_id = getattr(node, "id", None)
        if node_id:
            ids.add(node_id)
        children = getattr(node, "children", None)
        if children is not None:
            walk(children)

    walk(component)
    return ids


class TestFormatters:
    def test_fmt_cost(self):
        assert tab._fmt_cost(1.439) == "$1.439"
        assert tab._fmt_cost(None) == "—"
        assert tab._fmt_cost("x") == "—"

    def test_category_label(self):
        assert tab._category_label("agentic_coding") == "Programación agéntica"
        assert tab._category_label("overall") == "General"
        assert tab._category_label("browser_use") == "Uso del navegador"

    def test_a_category_the_map_does_not_know_keeps_a_readable_name(self):
        """LiveBench renames its categories from one release to the next: one not named here is still shown, not dropped."""
        assert tab._category_label("some_new_task") == "Some New Task"


class TestBuildLivebenchTable:
    def test_table_renders_categories_models_and_cost(self):
        table = tab._build_livebench_table(FIXTURE_DATA["models"], FIXTURE_DATA["categories"])
        text = _component_text(table)
        assert "Programación agéntica" in text
        assert "Claude Fable 5 Max Effort" in text
        assert "$1.439" in text
        assert [node.children for node in _nodes(table) if type(node).__name__ == "Th"] == ["#", "Modelo", "General", "Razonamiento", "Programación", "Programación agéntica", "Coste / tarea"]
        assert "🥇" in text  # rank 1 medal

    def test_the_rows_hang_from_a_body_under_a_header(self):
        """T-296: the structure DataTables and a screen reader expect, like every other table of the tab."""
        table = tab._build_livebench_table(FIXTURE_DATA["models"], FIXTURE_DATA["categories"])
        names = [type(node).__name__ for node in _nodes(table)]
        assert names.count("Thead") == 1 and names.count("Tbody") == 1
        head = next(node for node in _nodes(table) if type(node).__name__ == "Thead")
        body = next(node for node in _nodes(table) if type(node).__name__ == "Tbody")
        assert type(head.children).__name__ == "Tr" and sum(type(node).__name__ == "Th" for node in _nodes(head)) == len(FIXTURE_DATA["categories"]) + 3  # place, model, the categories, cost
        assert len(body.children) == len(FIXTURE_DATA["models"]) and all(type(row).__name__ == "Tr" for row in body.children)


class TestRenderLivebenchSection:
    def test_no_data_placeholder(self):
        with patch.object(tab, "_load_livebench", return_value={}):
            section = tab._render_livebench_section()
        text = _component_text(section)
        assert "Aún no hay datos de benchmarks" in text
        assert "src.etl.benchmarks.livebench_etl" in text

    def test_with_data(self):
        with patch.object(tab, "_load_livebench", return_value=FIXTURE_DATA):
            section = tab._render_livebench_section()
        text = _component_text(section)
        assert "2026-06-25" in text
        assert "Claude Fable 5 Max Effort" in text
        assert "livebench.ai" in text
        for spanish in ("Modelos clasificados", "Versión", "Líder general · 83", "Última actualización: 2026-08-28"):
            assert spanish in text, spanish

    def test_a_file_without_a_release_shows_the_dash_not_the_word_none(self):
        """The ETL writes ``"release": null`` when the page names none: the card says so with the tab's own dash."""
        with patch.object(tab, "_load_livebench", return_value={**FIXTURE_DATA, "release": None}):
            section = tab._render_livebench_section()
        cards = [node.children for node in _nodes(section) if type(node).__name__ == "H6"]
        assert "None" not in _component_text(section)
        assert cards == ["2", "—", "Claude Fable 5 Max Effort"]  # ranked models, release, leader


class TestRenderBenchmarksTab:
    def test_livebench_source_tab_is_registered(self):
        """The full tab must keep all sources and expose the LiveBench tab."""
        leaderboard = {"fetched_at": "2026-08-28T00:00:00+00:00", "count": 1, "models": [{"name": "Model A", "creator": "X", "open_weights": True, "intelligence_index": 50.0}]}
        bridgebench = [{"model": "Model A", "quality": 1.0, "vibe": 2.0}]
        with patch.object(tab, "_load_json_file", side_effect=lambda name: leaderboard if name == "model_leaderboard_latest.json" else {}), patch.object(tab, "_load_benchmark_category", return_value=bridgebench):
            rendered = tab.render_benchmarks_tab()
        text = _component_text(rendered)
        for label in ("Ranking comunitario de LLM", "LiveBench", "BridgeBench.ai", "Ranking de modelos"):
            assert label in text
        # Existing ids must stay intact (single callback pattern preserved).
        ids = _component_ids(rendered)
        assert "benchmark-category-tabs" in ids
        assert "leaderboard-llm-body" in ids
        assert "leaderboard-llm-filter-open" in ids
        assert "benchmarks-source-tabs" in ids


def _nodes(node):
    """Every component and raw string of a tree; a single component child is walked like a list of one."""
    yield node
    children = getattr(node, "children", None)
    if children is None:
        return
    for child in children if isinstance(children, (list, tuple)) else [children]:
        yield from _nodes(child)


def _texts(root) -> list[str]:
    return [node for node in _nodes(root) if isinstance(node, str)]


# --- The tab's words are Spanish (T-248) ---


class TestTheTabSpeaksSpanish:
    def test_the_table_headers_and_the_source_bar(self):
        table = tab._build_livebench_table(FIXTURE_DATA["models"], FIXTURE_DATA["categories"])
        assert [node.children for node in _nodes(table) if type(node).__name__ == "Th"] == ["#", "Modelo", "General", "Razonamiento", "Programación", "Programación agéntica", "Coste / tarea"]
        with patch.object(tab, "_load_livebench", return_value={}):
            bar = next(node for node in _nodes(tab.render_benchmarks_tab()) if getattr(node, "id", None) == "benchmarks-source-tabs")
        assert [tab_.label for tab_ in bar.children] == ["🌐 Ranking comunitario", "🧪 LiveBench", "🆕 Modelos nuevos", "🏆 BridgeBench.ai", "📊 Ranking de modelos"]
    def test_the_text_of_the_section(self):
        with patch.object(tab, "_load_livebench", return_value=FIXTURE_DATA):
            text = " ".join(_texts(tab._render_livebench_section()))
        assert "Benchmark de LLM sin contaminación" in text and "🧪 LiveBench" in text
