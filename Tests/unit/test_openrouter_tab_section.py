"""Tests for the OpenRouter "New Models" section of the Benchmarks tab.

Renders the section against fixture data (no repo ``data/`` dependency and no
network access).
"""

from unittest.mock import patch

from src.web.dashboard.components import benchmarks_tab as tab

FIXTURE_NEW_MODELS = {
    "source": "openrouter.ai",
    "source_url": "https://openrouter.ai/api/v1/models",
    "generated_at": "2026-08-28T12:45:18+00:00",
    "total_models": 387,
    "tracked_since": "2026-08-27T06:00:00+00:00",
    "new_models_count": 2,
    "is_baseline_run": False,
    "new_models": [
        {
            "id": "tencent/hy4-preview",
            "name": "Tencent: Hy4 preview",
            "created": 1787897375,
            "created_iso": "2026-08-28T06:09:35+00:00",
            "context_length": 1048576,
            "prompt_price_per_mtok": 0.834,
            "completion_price_per_mtok": 2.501,
            "provider": "tencent",
            "modality": "text->text",
            "first_seen": "2026-08-28T12:45:18+00:00",
        },
        {
            "id": "newco/fresh-model",
            "name": "NewCo: Fresh",
            "created": 1787900000,
            "created_iso": "2026-08-28T07:06:40+00:00",
            "context_length": 128000,
            "prompt_price_per_mtok": 0.0,
            "completion_price_per_mtok": None,
            "provider": "newco",
            "modality": "text->text",
            "first_seen": "2026-08-28T12:45:18+00:00",
        },
    ],
    "models": [],
}

FIXTURE_BASELINE = {**FIXTURE_NEW_MODELS, "new_models": [], "new_models_count": 0, "is_baseline_run": True}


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
    def test_fmt_context(self):
        assert tab._fmt_context(1048576) == "1.0M"
        assert tab._fmt_context(128000) == "128K"
        assert tab._fmt_context(512) == "512"
        assert tab._fmt_context(None) == "—"
        assert tab._fmt_context("x") == "—"

    def test_fmt_date(self):
        assert tab._fmt_date("2026-08-28T12:45:18+00:00") == "2026-08-28"
        assert tab._fmt_date(None) == "—"
        assert tab._fmt_date("") == "—"


class TestBuildNewModelsTable:
    def test_table_renders_rows(self):
        table = tab._build_new_models_table(FIXTURE_NEW_MODELS["new_models"])
        text = _component_text(table)
        assert "Tencent: Hy4 preview" in text
        assert "tencent/hy4-preview" in text
        assert "1.0M" in text  # context
        assert "$0.8340" in text  # $/Mtok in (reused _fmt_price, 4 decimals < $1)
        assert "$2.50" in text  # $/Mtok out
        assert "Gratis" in text  # zero price renders as Gratis
        assert [node.children for node in _nodes(table) if type(node).__name__ == "Th"] == ["Modelo", "ID", "Contexto", "$/Mtok entrada", "$/Mtok salida", "Fecha"]
        assert "—" in text  # missing completion price
        assert "2026-08-28" in text  # first_seen date

    def test_the_rows_hang_from_a_body_under_a_header(self):
        """T-296: the structure DataTables and a screen reader expect, like every other table of the tab."""
        table = tab._build_new_models_table(FIXTURE_NEW_MODELS["new_models"])
        names = [type(node).__name__ for node in _nodes(table)]
        assert names.count("Thead") == 1 and names.count("Tbody") == 1
        head = next(node for node in _nodes(table) if type(node).__name__ == "Thead")
        body = next(node for node in _nodes(table) if type(node).__name__ == "Tbody")
        assert type(head.children).__name__ == "Tr" and sum(type(node).__name__ == "Th" for node in _nodes(head)) == 6
        assert len(body.children) == len(FIXTURE_NEW_MODELS["new_models"]) and all(type(row).__name__ == "Tr" for row in body.children)


class TestRenderOpenRouterSection:
    def test_no_data_placeholder(self):
        with patch.object(tab, "_load_openrouter_models", return_value={}):
            section = tab._render_openrouter_new_models_section()
        text = _component_text(section)
        assert "Aún no hay datos de benchmarks" in text
        assert "src.etl.benchmarks.openrouter_models_etl" in text

    def test_with_data_summary_and_table(self):
        with patch.object(tab, "_load_openrouter_models", return_value=FIXTURE_NEW_MODELS):
            section = tab._render_openrouter_new_models_section()
        text = _component_text(section)
        assert "2 modelos nuevos desde 2026-08-27" in text
        assert "387 modelos en el catálogo de OpenRouter" in text
        assert "openrouter.ai/models" in text
        assert "Tencent: Hy4 preview" in text
        for spanish in ("Modelos nuevos", "Modelos en el catálogo", "Seguimiento desde", "Última actualización: 2026-08-28"):
            assert spanish in text, spanish

    def test_one_new_model_reads_in_the_singular(self):
        """The line above the table agrees in number with what it counts."""
        one = {**FIXTURE_NEW_MODELS, "new_models": FIXTURE_NEW_MODELS["new_models"][:1]}
        with patch.object(tab, "_load_openrouter_models", return_value=one):
            section = tab._render_openrouter_new_models_section()
        assert "1 modelo nuevo desde 2026-08-27 · 387 modelos en el catálogo de OpenRouter" in _component_text(section)

    def test_the_line_says_so_when_no_baseline_exists_yet(self):
        """A file without ``tracked_since`` says «desde la línea base»: the ``or`` next to the formatted date never fired,
        because the formatter answers a dash for an empty date, so the line read «desde —"."""
        never_tracked = {**FIXTURE_NEW_MODELS, "tracked_since": ""}
        with patch.object(tab, "_load_openrouter_models", return_value=never_tracked):
            section = tab._render_openrouter_new_models_section()
        assert "2 modelos nuevos desde la línea base · 387 modelos en el catálogo" in _component_text(section)

    def test_baseline_note_when_empty(self):
        with patch.object(tab, "_load_openrouter_models", return_value=FIXTURE_BASELINE):
            section = tab._render_openrouter_new_models_section()
        text = _component_text(section)
        assert "No hay modelos nuevos desde la línea base" in text
        assert "se marcaron como vistos" in text
        assert "0 modelos nuevos desde" in text


class TestRenderBenchmarksTab:
    def test_new_models_source_tab_is_registered(self):
        """The full tab must keep all sources and expose the New Models tab."""
        leaderboard = {"fetched_at": "2026-08-28T00:00:00+00:00", "count": 1, "models": [{"name": "Model A", "creator": "X", "open_weights": True, "intelligence_index": 50.0}]}
        bridgebench = [{"model": "Model A", "quality": 1.0, "vibe": 2.0}]
        with (
            patch.object(tab, "_load_json_file", side_effect=lambda name: leaderboard if name == "model_leaderboard_latest.json" else {}),
            patch.object(tab, "_load_openrouter_models", return_value=FIXTURE_NEW_MODELS),
            patch.object(tab, "_load_benchmark_category", return_value=bridgebench),
        ):
            rendered = tab.render_benchmarks_tab()
        text = _component_text(rendered)
        for label in ("Ranking comunitario de LLM", "LiveBench", "Modelos nuevos", "BridgeBench.ai", "Ranking de modelos"):
            assert label in text
        # The new-models feed content renders inside the full tab.
        assert "Tencent: Hy4 preview" in text
        assert [node.children for node in _nodes(rendered) if getattr(node, "id", None) == "benchmarks-source-tabs"][0].__len__() == 5  # the five sources
        assert [tab_.label for tab_ in next(node for node in _nodes(rendered) if getattr(node, "id", None) == "benchmarks-source-tabs").children] == SPANISH_SOURCES
        for node in _nodes(rendered):
            if type(node).__name__ == "Th":
                assert node.children in SPANISH_HEADERS, node.children
        # Existing ids must stay intact (single callback pattern preserved).
        ids = _component_ids(rendered)
        assert "benchmark-category-tabs" in ids
        assert "leaderboard-llm-body" in ids
        assert "leaderboard-llm-filter-open" in ids
        assert "benchmarks-source-tabs" in ids


# --- The tab's words are Spanish (T-248) ---
SPANISH_SOURCES = ["🌐 Ranking comunitario", "🧪 LiveBench", "🆕 Modelos nuevos", "🏆 BridgeBench.ai", "📊 Ranking de modelos"]
SPANISH_HEADERS = {
    "#", "Modelo", "Calidad", "Vibe", "Cob.", "Seg.", "Depur.", "Refac.", "Aluc.", "Razon.", "UI", "Veloc.", "Puntuación",
    "General", "Razonamiento", "Programación", "Programación agéntica", "Coste / tarea",
    "Creador", "Tipo", "Inteligencia", "Arena", "Precio entrada", "Precio salida", "Contexto", "Lanzamiento",
    "Organización", "Licencia", "Votos", "Matemáticas", "Arena ELO", "Precio por imagen",
    "ID", "$/Mtok entrada", "$/Mtok salida", "Fecha",
    "Front End", "Back End", "1 intento", "Confianza", "Efic.", "Coste",
}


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


def _command(root) -> str:
    """The command a placeholder names, as one copies it: the pieces of its line run together (it may wrap after a dot)."""
    return "".join(_texts(next(node for node in _nodes(root) if type(node).__name__ == "Code")))


def _headers(root) -> list[str]:
    return [node.children for node in _nodes(root) if type(node).__name__ == "Th"]


class TestTheTabSpeaksSpanish:
    """Headers, labels, cards, dropdowns and the names of the subtabs: a source's proper name stays (BridgeBench.ai,
    LiveBench, LMArena, OpenRouter), a common noun is translated."""

    LEADERBOARD_MODELS = [
        {"name": "Model A", "creator": "X", "open_weights": True, "intelligence_index": 50.0, "price_input_per_1m": 0, "context_length": 4096},
        {"name": "Model B", "creator": "Y", "open_weights": False, "intelligence_index": 61.5, "price_input_per_1m": 2.5},
    ]
    LEADERBOARD = {"fetched_at": "2026-08-28T00:00:00+00:00", "count": 2, "models": LEADERBOARD_MODELS}

    def _leaderboard_files(self):
        return lambda name: self.LEADERBOARD if name == "model_leaderboard_latest.json" else {}

    def test_the_model_leaderboard_tables(self):
        table = tab._build_llm_leaderboard_table(self.LEADERBOARD_MODELS)
        assert _headers(table) == ["#", "Modelo", "Creador", "Tipo", "Inteligencia", "Arena", "Precio entrada", "Precio salida", "Contexto", "Lanzamiento"]
        texts = _texts(table)
        assert "Gratis" in texts and "Abiertos" in texts and "Propietario" in texts and "50,0" in texts and "61,5" in texts
        assert "Velocidad" not in texts and "TTFT" not in texts  # what the keyless sources do not give, the table does not promise
        one_open = [text for node in tab._build_llm_leaderboard_body(self.LEADERBOARD, filter_open="open") for text in _texts(node)]
        assert "Model A" in one_open and "Model B" not in one_open  # one open model is left
        assert [text for node in tab._build_llm_leaderboard_body({"models": []}, filter_open="open") for text in _texts(node)][0] == "Ningún modelo coincide con el filtro actual."
        image = tab._build_arena_image_table([{"model_name": "Model A", "organization": "Org", "license": "MIT", "rating": 1100, "votes": 900, "rank": 1, "price_per_image": None}])
        assert _headers(image) == ["#", "Modelo", "Organización", "Licencia", "Arena ELO", "Votos"]
        priced = tab._build_arena_image_table([{"model_name": "Model A", "organization": "Org", "license": "MIT", "rating": 1100, "votes": 900, "rank": 1, "price_per_image": 0.04}])
        assert _headers(priced) == ["#", "Modelo", "Organización", "Licencia", "Arena ELO", "Votos", "Precio por imagen"]

    def test_the_model_leaderboard_sections(self):
        with patch.object(tab, "_load_json_file", side_effect=self._leaderboard_files()):
            section = tab._render_model_leaderboard_section()
            llm = tab._render_llm_leaderboard_section(self.LEADERBOARD)
        llm_text = " ".join(_texts(llm))
        for spanish in ("Modelos en total", "Con puntuación", "Pesos abiertos", "Propietarios", "Mejor inteligencia", "Mejor en Arena", "Índice de Inteligencia: Artificial Analysis vía ", " (CC BY 4.0)"):
            assert spanish in llm_text, spanish
        dropdowns = [node for node in _nodes(llm) if type(node).__name__ == "Dropdown"]
        assert [option["label"] for dropdown in dropdowns for option in dropdown.options] == [
            "Inteligencia", "Arena", "Precio de entrada ($/1M)", "Precio de salida ($/1M)", "Contexto", "Lanzamiento", "Nombre",
            "Todos los modelos", "Pesos abiertos", "Propietarios",
        ]
        assert next(node for node in _nodes(llm) if getattr(node, "id", None) == "leaderboard-llm-search").placeholder == "Buscar en el ranking…"
        section_text = " ".join(_texts(section))
        assert "Ranking de modelos" in section_text and "Última actualización: 28 ago 2026" in section_text
        assert [tab_.label for tab_ in next(node for node in _nodes(section) if getattr(node, "id", None) == "leaderboard-category-tabs").children] == ["🤖 Ranking de LLM", "🎨 Arena de imagen"]
        with patch.object(tab, "_load_json_file", return_value={}):
            placeholder = tab._render_llm_leaderboard_section()
            no_data = " ".join(_texts(placeholder))
            image_no_data = " ".join(_texts(tab._render_arena_image_section()))
        assert "Ranking de LLM: sin datos" in no_data and _command(placeholder) == "python -m src.etl.benchmarks.model_leaderboard_etl" and "No necesita ninguna clave" in no_data
        assert "Artificial Analysis" not in no_data and "API_KEY" not in no_data and "clave gratuita" not in no_data  # the placeholder no longer sends anyone to get a key
        assert "Arena de imagen: sin datos" in image_no_data

    def test_the_bridgebench_tables(self):
        """V3 (T-047): the overall table carries the global score and the nine axes; two category rankings remain; no V2 column is left."""
        for key in ("overall", "reasoning", "security", "trustworthiness", "efficiency", "speed", "cost", "score", "model"):
            assert tab.COLUMN_LABELS[key] not in {"Overall", "Reason", "Sec", "Trust", "Effic", "Speed", "Cost", "Score", "Model"}
        assert {tab.COLUMN_LABELS[key] for key in ("frontend", "backend", "rank")} == {"Front End", "Back End", "#"}  # the source's own axis names
        assert not {"quality", "vibe", "coverage", "debugging", "refactoring", "hallucination", "ui", "bs"} & set(tab.COLUMN_LABELS)  # V2 went with its page
        assert [config["label"] for config in tab.BENCHMARK_CATEGORIES.values()] == ["🏆 General", "🔒 Seguridad", "🧠 Razonamiento"]
        assert all(config["description"].isascii() is False for config in tab.BENCHMARK_CATEGORIES.values())  # every description carries a Spanish accent: none was left in English
        rows = [
            {
                "rank": 1,
                "model": "Model A",
                "overall": 760,
                "reasoning": 920,
                "frontend": 700,
                "backend": 650,
                "one_shot": 610,
                "security": 650,
                "trustworthiness": 720,
                "efficiency": 590,
                "speed": 380,
                "cost": 440,
            },
            {
                "rank": 4,
                "model": "Model B",
                "overall": 647,
                "reasoning": 880,
                "frontend": 500,
                "backend": 480,
                "one_shot": 450,
                "security": 200,
                "trustworthiness": 400,
                "efficiency": 300,
                "speed": 260,
                "cost": 580,
            },
        ]
        assert _headers(tab._build_table(rows, "overall")) == ["#", "Modelo", "General", "Razon.", "Front End", "Back End", "1 intento", "Seg.", "Confianza", "Efic.", "Veloc.", "Coste"]
        assert _headers(tab._build_table(rows, "security")) == ["#", "Modelo", "Puntuación"]
        assert _texts(tab._build_table([], "security")) == ["Sin datos."]
        # the colour is relative to the column: the best of it green, the worst red, whatever the scale of the site
        # the colour is relative to the column, and it is a class: the sheets paint every cell one colour with !important, so an inline colour never showed
        assert [tab._score_cell(v, True, (647, 760)).className for v in ("760", "728", "693", "647")] == ["wt-score wt-score-top", "wt-score wt-score-high", "wt-score wt-score-mid", "wt-score wt-score-low"]
        assert getattr(tab._score_cell("760", True), "className", None) is None and tab._score_cell("760", True).style == {"textAlign": "center"}  # without a scale, printed as it is
        with patch.object(tab, "_load_benchmark_category", return_value=[]):
            missing = " ".join(_texts(tab._build_category_tab("security")))
        assert "🔒 Seguridad: sin datos" in missing and "Ejecuta el ETL para generarlo" in missing

    def test_the_bridgebench_section(self):
        rows = [{"rank": 1, "model": "Model A", "overall": 760, "frontend": 700}, {"rank": 2, "model": "Model B", "overall": 728, "frontend": 800}]
        with patch.object(tab, "_load_benchmark_category", return_value=rows):
            section = tab._render_bridgebench_section()
        text = " ".join(_texts(section))
        for spanish in ("🏆 Benchmarks de programación con IA", "Modelos clasificados", "Líder general", "Líder en Front End", "Fuente", "Benchmarks de programación con IA", "760 pts", "800 pts"):
            assert spanish in text, spanish
        assert [node.label for node in next(node for node in _nodes(section) if getattr(node, "id", None) == "benchmark-category-tabs").children] == ["🏆 General", "🔒 Seguridad", "🧠 Razonamiento"]

    def test_the_community_leaderboard(self):
        entry = {"rank": 1, "model": "Model A", "organization": "Org", "license": "MIT", "rating": 1500.2, "votes": 1200, "categories": {"overall": {"rating": 1500.2, "votes": 1200}, "coding": {"rating": 1480.0, "votes": 900}, "math": None}, "leaderboard_publish_date": "2026-11-22", "openrouter_id": "org/model-a"}
        data = {"scores": [entry], "board_size": 427, "fetched_at": "2026-12-01T10:00:00+00:00", "pricing": []}
        with patch.object(tab, "_load_community_leaderboard", return_value=data):
            section = tab._render_community_leaderboard_section()
        text = " ".join(_texts(section))
        for spanish in ("🌐 Ranking comunitario de LLM", "Clasificación de LMArena", "Publicado: 22 nov 2026", "Modelos en la tabla", "En la clasificación general", "Con modelo en OpenRouter", "Organización", "Licencia", "Programación", "Matemáticas", "Arena: ", "(CC BY 4.0)"):
            assert spanish in text, spanish
        assert "2026-12-01" not in text  # the date of the board, not the date of the file
        assert "MT-bench" not in text and "MMLU" not in text and "community-leaderboard-tabs" not in _component_ids(section)  # the pricing subtab went with the third-party list
        with patch.object(tab, "_load_community_leaderboard", return_value={}):
            no_data = " ".join(_texts(tab._render_community_leaderboard_section()))
        assert "Ranking comunitario de LLM: sin datos" in no_data and "Ejecuta el ETL para rellenarlo" in no_data

    def test_the_model_leaderboard_callback(self):
        import dash

        app = dash.Dash("test-benchmarks-models")
        tab.register_benchmarks_callbacks(app)
        (spec,) = app.callback_map.values()
        update = spec["callback"].__wrapped__
        flat = lambda tree: [text for node in (tree if isinstance(tree, list) else [tree]) for text in _texts(node)]
        with patch.object(tab, "_load_json_file", return_value={}):
            assert "Ranking de LLM: sin datos" in " ".join(flat(update("", "intelligence_index", "all")))
        with patch.object(tab, "_load_json_file", side_effect=RuntimeError("boom")):
            assert flat(update("", "intelligence_index", "all")) == ["Error al actualizar el ranking: RuntimeError: boom"]  # the type before the message (T-410)
        with patch.object(tab, "_load_json_file", side_effect=self._leaderboard_files()):
            assert "Modelo" in flat(update(None, None, None))

    def test_the_files_are_read_through_get_data_path(self, tmp_path, monkeypatch):
        """Like every other tab: the path follows the project root of the run, so a temp root is honored and never data/."""
        import json as json_module

        assert not hasattr(tab, "_get_project_root")
        seen = []

        def fake_get_data_path(*parts):
            seen.append(parts)
            return str(tmp_path.joinpath(*parts))

        monkeypatch.setattr(tab, "get_data_path", fake_get_data_path)
        tmp_path.joinpath("benchmarks").mkdir()
        livebench = {"release": "2026-06-25", "models": [{"rank": 1, "model": "Model A", "overall": 83.0}]}
        tmp_path.joinpath("benchmarks", "livebench_latest.json").write_text(json_module.dumps(livebench), encoding="utf-8")
        tmp_path.joinpath("benchmarks", "bridgebench_overall.json").write_text(
            json_module.dumps({"fetched_at": "2026-08-28T00:00:00+00:00", "models": [{"rank": 1, "model": "Model A", "score": 90.5}]}), encoding="utf-8"
        )
        tmp_path.joinpath("benchmarks", "openrouter_models_latest.json").write_text(json_module.dumps(FIXTURE_NEW_MODELS), encoding="utf-8")
        assert tab._load_livebench()["release"] == "2026-06-25"
        assert tab._load_benchmark_category("overall") == [{"rank": 1, "model": "Model A", "score": 90.5}]
        assert tab._load_community_leaderboard() == {} and tab._load_leaderboard() == {} and tab._load_arena_image() == {} and tab._load_openrouter_models()["total_models"] == 387
        assert sorted(seen) == [
            ("benchmarks", "arena_image_latest.json"),
            ("benchmarks", "bridgebench_overall.json"),
            ("benchmarks", "livebench_latest.json"),
            ("benchmarks", "llm_leaderboard.json"),
            ("benchmarks", "model_leaderboard_latest.json"),
            ("benchmarks", "openrouter_models_latest.json"),
        ]
