"""The model leaderboard of the Benchmarks tab (T-038): the three files the keyless ETL writes, and nothing else.

``model_leaderboard_latest.json`` (OpenRouter + models.dev + LMArena), ``llm_leaderboard.json`` (the LMArena text
boards) and ``arena_image_latest.json`` (the LMArena text-to-image board) are what
``src/etl/benchmarks/model_leaderboard_etl.py`` writes. The tab reads them through ``get_data_path``; here they are
hand-built and swapped into the loaders, and the callback is called the way the browser calls it (POST
/_dash-update-component on a Dash app through Flask's test client), so what ``dash.ctx`` holds is Dash's own. Fixtures
only: nothing under data/ is read or written and no network is touched.
"""

import inspect
import json
import logging
import re

import dash
import pytest

from src.web.dashboard.components import benchmarks_tab as tab

LEADERBOARD_FILE = "model_leaderboard_latest.json"
ETL_COMMAND = "python -m src.etl.benchmarks.model_leaderboard_etl"
LLM_CREDITS = "Índice de Inteligencia: Artificial Analysis vía OpenRouter · Arena: LMArena (CC BY 4.0) · Precios y límites: OpenRouter y models.dev (MIT)"
LLM_HEADERS = ["#", "Modelo", "Creador", "Tipo", "Inteligencia", "Arena", "Precio entrada", "Precio salida", "Contexto", "Lanzamiento"]
SORT_LABELS = ["Inteligencia", "Arena", "Precio de entrada ($/1M)", "Precio de salida ($/1M)", "Contexto", "Lanzamiento", "Nombre"]
FILTER_LABELS = ["Todos los modelos", "Pesos abiertos", "Propietarios"]
SEARCH, SORT, FILTER, BODY, SUBTABS = "leaderboard-llm-search", "leaderboard-llm-sort", "leaderboard-llm-filter-open", "leaderboard-llm-body", "leaderboard-category-tabs"


# --- fixtures: the shapes the ETL writes (src/models/benchmarks.py), trimmed to what makes the tests differ ---------
def _arena(rank: int, rating: float, votes: int, name: str) -> dict:
    return {"rank": rank, "rating": rating, "votes": votes, "model_name": name}


def _model(model_id: str, name: str, creator: str, **fields) -> dict:
    row = {
        "id": model_id,
        "name": name,
        "creator": creator,
        "open_weights": False,
        "release_date": None,
        "knowledge_cutoff": None,
        "context_length": None,
        "max_output_tokens": None,
        "price_input_per_1m": None,
        "price_output_per_1m": None,
        "price_cache_read_per_1m": None,
        "price_blended_3_to_1": None,
        "intelligence_index": None,
        "aa_sub_indexes": {},
        "price_per_image": None,
        "arena": None,
        "provenance": {},
    }
    row.update(fields)
    return row


CLAUDE = _model("anthropic/claude-fable-5.2", "Anthropic: Claude Fable 5.2", "anthropic", intelligence_index=71.3, price_input_per_1m=8.0, price_output_per_1m=40.0, context_length=1_000_000, release_date="2026-11-09", arena={"overall": _arena(4, 1501.4, 12345, "Claude Fable 5.2 (Max)"), "coding": None, "math": None})
GEMINI = _model("google/gemini-4-carbon", "Google: Gemini 4 Carbon", "google", open_weights=True, intelligence_index=69.0, price_input_per_1m=2.0, price_output_per_1m=12.0, context_length=1_048_576, release_date="2026-10", arena={"overall": _arena(1, 1538.87, 4255, "Gemini 4 Carbon (High)"), "coding": _arena(2, 1520.1, 3000, "Gemini 4 Carbon (High)"), "math": _arena(3, 1501.0, 2900, "Gemini 4 Carbon (High)")})
GPT = _model("openai/gpt-4.1", "OpenAI: GPT-4.1", "openai", intelligence_index=55.5, price_input_per_1m=2.0, price_output_per_1m=8.0, context_length=1_047_576, release_date="2025-04-14")
DEEPSEEK = _model("deepseek/deepseek-chat", "DeepSeek: DeepSeek V4", "deepseek", open_weights=True, price_input_per_1m=0.0, price_output_per_1m=0.0, context_length=128_000, release_date="2025-12")
KIMI = _model("moonshotai/kimi-k3", "Moonshot AI: Kimi K3", "moonshotai", open_weights=True, intelligence_index=48.0, price_input_per_1m=0.6, price_output_per_1m=2.5, context_length=262_144, release_date="2026-04-01", arena={"overall": _arena(9, 1477.2, 800, "Kimi K3 (Max)"), "coding": None, "math": None})
AUTO = _model("openrouter/auto", "OpenRouter: Auto", "openrouter")
MODELS = [CLAUDE, GEMINI, GPT, DEEPSEEK, KIMI, AUTO]
SHORT = {"anthropic/claude-fable-5.2": "Claude", "google/gemini-4-carbon": "Gemini", "openai/gpt-4.1": "GPT", "deepseek/deepseek-chat": "DeepSeek", "moonshotai/kimi-k3": "Kimi", "openrouter/auto": "Auto"}
LEADERBOARD = {"source": "model_leaderboard", "sources": {}, "fetched_at": "2026-12-01T18:17:53.361109+00:00", "count": 6, "stats": {}, "models": MODELS}

SCORES = {
    "source": "lmarena_text",
    "fetched_at": "2026-12-01T18:17:53.361109+00:00",
    "leaderboard_publish_date": "2026-11-22",
    "board_size": 427,
    "count": 3,
    "scores": [
        {"model": "Gemini 4 Carbon (High)", "organization": "google", "license": "Proprietary", "rating": 1538.87, "votes": 4255, "rank": 1, "categories": {"overall": _arena(1, 1538.87, 4255, "Gemini 4 Carbon (High)"), "coding": _arena(2, 1520.1, 3000, "Gemini 4 Carbon (High)"), "math": _arena(3, 1501.0, 2900, "Gemini 4 Carbon (High)")}, "leaderboard_publish_date": "2026-11-22", "openrouter_id": "google/gemini-4-carbon"},
        {"model": "ERNIE 5.1", "organization": "baidu", "license": "Proprietary", "rating": 1440.6, "votes": 2100, "rank": 38, "categories": {"overall": _arena(38, 1440.6, 2100, "ERNIE 5.1"), "coding": None, "math": None}, "leaderboard_publish_date": "2026-11-22", "openrouter_id": None},
        {"model": "LongCat-Flash-Chat", "organization": "meituan", "license": None, "rating": None, "votes": None, "rank": None, "categories": {"overall": None, "coding": _arena(71, 1399.0, 120, "LongCat-Flash-Chat"), "math": _arena(80, 1388.6, 110, "LongCat-Flash-Chat")}, "leaderboard_publish_date": "2026-11-22", "openrouter_id": None},
    ],
}

IMAGE = {
    "source": "lmarena_text_to_image",
    "fetched_at": "2026-12-01T18:17:53.361109+00:00",
    "leaderboard_publish_date": "2026-11-29",
    "board_size": 88,
    "count": 3,
    "models": [
        {"model_name": "GPT-Image-2.5 Sunburst", "organization": "openai", "license": "Proprietary", "rating": 1429.67, "votes": 83564, "rank": 1, "price_per_image": None, "openrouter_id": "openai/gpt-image-2.5-sunburst", "leaderboard_publish_date": "2026-11-29"},
        {"model_name": "Grok Imagine Image 2.0", "organization": "xai", "license": "Proprietary", "rating": 1400.0, "votes": 5000, "rank": 3, "price_per_image": 0.01, "openrouter_id": "x-ai/grok-imagine-image-2.0", "leaderboard_publish_date": "2026-11-29"},
        {"model_name": "FLUX.2 [max]", "organization": "bfl", "license": "Proprietary", "rating": 1410.6, "votes": 400, "rank": 2, "price_per_image": None, "openrouter_id": None, "leaderboard_publish_date": "2026-11-29"},
    ],
}


# --- helpers: read a Dash tree the way the page shows it ------------------------------------------------


def _nodes(node):
    """Every component and raw string of a tree; a single component child is walked like a list of one."""
    if isinstance(node, (list, tuple)):
        for item in node:
            yield from _nodes(item)
        return
    yield node
    children = getattr(node, "children", None)
    if children is None:
        return
    for child in children if isinstance(children, (list, tuple)) else [children]:
        yield from _nodes(child)


def _texts(root) -> list[str]:
    return [node for node in _nodes(root) if isinstance(node, str)]


def _text(root) -> str:
    """The text of a tree as one line (a cell with two lines, a label and its value), whitespace collapsed."""
    return re.sub(r"\s+", " ", " ".join(_texts(root))).strip()


def _command_code(root):
    """The code element of a placeholder: the command it names, in the pieces a line may wrap after."""
    return next(node for node in _nodes(root) if type(node).__name__ == "Code")


def _command(root) -> str:
    """The command a placeholder names, as one copies it: the pieces of its line run together."""
    return "".join(_texts(_command_code(root)))


def _text_json(node) -> str:
    """The same text from the JSON a callback answered: a serialised component keeps its children under ``props``."""
    if isinstance(node, str):
        return node
    if isinstance(node, list):
        return " ".join(_text_json(item) for item in node)
    if isinstance(node, dict):
        return _text_json(node.get("props", {}).get("children", node.get("children")))
    return ""


def _headers(root) -> list[str]:
    return [node.children for node in _nodes(root) if type(node).__name__ == "Th"]


def _rows(root) -> list[list[str]]:
    """Each body row as the text of its cells (a cell with two lines reads with a space between them)."""
    return [[re.sub(r"\s+", " ", " ".join(_texts(cell))).strip() for cell in row.children] for row in _nodes(root) if type(row).__name__ == "Tr" and type(row.children[0]).__name__ == "Td"]


def _ids(root) -> list[str]:
    return [node.id for node in _nodes(root) if getattr(node, "id", None) is not None]


def _by_id(root, ident):
    return next(node for node in _nodes(root) if getattr(node, "id", None) == ident)


def _order(models: list[dict], sort_by: str) -> list[str]:
    return [SHORT[row["id"]] for row in tab._sort_models(models, sort_by)]


def _entry(ident, prop, value) -> dict:
    return {"id": ident, "property": prop, "value": value}


def _app() -> dash.Dash:
    app = dash.Dash("test-benchmarks-models")
    app.layout = tab.render_benchmarks_tab()
    tab.register_benchmarks_callbacks(app)
    return app


def _call(app, cb, inputs: list[dict], changed: list[str]) -> dict:
    """POST the callback as the browser would and return only the outputs it changed."""
    ident, prop = cb["output"].rsplit(".", 1)
    body = {"output": cb["output"], "outputs": {"id": ident, "property": prop}, "inputs": inputs, "changedPropIds": list(changed), "state": [{**spec, "value": None} for spec in cb["state"]]}
    response = app.server.test_client().post("/_dash-update-component", json=body)
    assert response.status_code == 200, response.get_data(as_text=True)[-800:]
    return {name: value for name, value in response.get_json()["response"].items() if value is not None}


def _view_inputs(search: str = "", sort_by: str = "intelligence_index", filter_open: str = "all") -> list[dict]:
    return [_entry(SEARCH, "value", search), _entry(SORT, "value", sort_by), _entry(FILTER, "value", filter_open)]


# --- numbers and dates, the way the dashboard writes them ------------------------------------------------


class TestFormatters:
    def test_numbers_take_a_decimal_comma_and_a_thousands_point(self):
        assert tab._fmt_number(1538.87) == "1.539"
        assert tab._fmt_number(71.3, 1) == "71,3"
        assert tab._fmt_number(69.0, 1) == "69,0"
        assert tab._fmt_number(12345) == "12.345"
        assert tab._fmt_number(0) == "0"
        assert tab._fmt_number("8") == "8"
        assert tab._fmt_number(None) == "—" and tab._fmt_number("soon") == "—"

    def test_dates_read_as_a_day_without_a_leading_zero(self):
        assert tab._fmt_day("2026-11-29") == "29 nov 2026"
        assert tab._fmt_day("2026-12-01") == "1 dic 2026"
        assert tab._fmt_day("2026-11-09T10:00:00+00:00") == "9 nov 2026"
        # A partial date (models.dev writes "2026-10" when the day is unknown) is shown as it comes.
        assert tab._fmt_day("2026-10") == "2026-10" and tab._fmt_day("2025") == "2025"
        assert tab._fmt_day(None) == "—" and tab._fmt_day("") == "—" and tab._fmt_day("soon") == "soon"

    def test_counts_agree_in_number(self):
        assert tab._count_models(1) == "1 modelo" and tab._count_models(6) == "6 modelos"

    def test_token_counts_are_compact_with_a_decimal_comma_and_a_space_before_the_letter(self):
        # As the Skills tab writes its counts: the zeros at the end go, and a space stands before the unit.
        assert tab._fmt_tokens(1_000_000) == "1 M" and tab._fmt_tokens(1_048_576) == "1,05 M" and tab._fmt_tokens(1_050_000) == "1,05 M"
        assert tab._fmt_tokens(2_000_000) == "2 M" and tab._fmt_tokens(1_500_000) == "1,5 M"
        assert tab._fmt_tokens(262_144) == "262,1 K" and tab._fmt_tokens(128_000) == "128 K" and tab._fmt_tokens(400_000) == "400 K"
        assert tab._fmt_tokens(131_072) == "131,1 K" and tab._fmt_tokens(8_192) == "8.192" and tab._fmt_tokens(0) == "0"
        assert tab._fmt_tokens(None) == "—" and tab._fmt_tokens("many") == "—" and tab._fmt_tokens(-5) == "—" and tab._fmt_tokens(True) == "—"

    def test_the_creator_column_shows_the_name_openrouter_spells_in_the_model_name(self):
        # 454 of the 470 names of the real run carry "Creator: " in front; the rest fall back on the creator id.
        assert tab._creator_name(CLAUDE) == "Anthropic" and tab._creator_name(KIMI) == "Moonshot AI" and tab._creator_name(AUTO) == "OpenRouter"
        assert tab._creator_name(_model("qwen/qwen2.5-72b", "Qwen2.5 72B Instruct", "qwen")) == "qwen"
        assert tab._creator_name({"name": "No creator at all"}) == "—" and tab._creator_name({}) == "—"

    def test_a_licence_keeps_its_name_except_the_two_generic_english_words(self):
        # Of the 122 text-board rows of the real run, 82 say Proprietary and the rest name a licence (MIT, Apache 2.0, OpenMDW-1.1).
        assert tab._license_name("Proprietary") == "Propietaria" and tab._license_name("Open") == "Abierta"
        assert tab._license_name("Apache 2.0") == "Apache 2.0" and tab._license_name("Modified MIT") == "Modified MIT"
        assert tab._license_name(None) == "—" and tab._license_name("") == "—"


# --- the LLM table --------------------------------------------------------------------------------------


class TestLlmTable:
    def test_the_columns(self):
        assert _headers(tab._build_llm_leaderboard_table(MODELS)) == LLM_HEADERS

    def test_a_row_reads_its_cells(self):
        claude, gemini, deepseek, auto = _rows(tab._build_llm_leaderboard_table([CLAUDE, GEMINI, DEEPSEEK, AUTO]))
        assert claude == ["1", "Anthropic: Claude Fable 5.2", "Anthropic", "Propietario", "71,3", "1.501 12.345 votos", "$8.00", "$40.00", "1 M", "9 nov 2026"]
        assert gemini == ["2", "Google: Gemini 4 Carbon", "Google", "Abiertos", "69,0", "1.539 4.255 votos", "$2.00", "$12.00", "1,05 M", "2026-10"]
        assert deepseek[6:8] == ["Gratis", "Gratis"] and deepseek[8:10] == ["128 K", "2025-12"]
        assert _rows(tab._build_llm_leaderboard_table([KIMI]))[0][8] == "262,1 K"
        # What the sources do not say reads as the tab's own dash, never as the word None.
        assert auto == ["4", "OpenRouter: Auto", "OpenRouter", "Propietario", "—", "—", "—", "—", "—", "—"]

    def test_the_default_order_is_intelligence_and_what_has_none_comes_last(self):
        assert _order(MODELS, "intelligence_index") == ["Claude", "Gemini", "GPT", "Kimi", "DeepSeek", "Auto"]

    @pytest.mark.parametrize(
        ("sort_by", "expected"),
        [
            ("arena", ["Gemini", "Claude", "Kimi", "DeepSeek", "GPT", "Auto"]),  # the Arena rating, overall; the rest by name
            ("price_input_per_1m", ["DeepSeek", "Kimi", "Gemini", "GPT", "Claude", "Auto"]),  # cheapest first; a tie keeps the name order
            ("price_output_per_1m", ["DeepSeek", "Kimi", "GPT", "Gemini", "Claude", "Auto"]),
            ("context_length", ["Gemini", "GPT", "Claude", "Kimi", "DeepSeek", "Auto"]),
            ("release_date", ["Claude", "Gemini", "Kimi", "DeepSeek", "GPT", "Auto"]),
            ("name", ["Claude", "DeepSeek", "Gemini", "Kimi", "GPT", "Auto"]),
        ],
    )
    def test_every_sort_option(self, sort_by, expected):
        assert _order(MODELS, sort_by) == expected

    def test_an_unknown_sort_falls_back_on_intelligence(self):
        assert _order(MODELS, "median_ttft") == _order(MODELS, "intelligence_index")

    def test_the_sort_and_filter_options_in_the_briefs_order(self):
        assert [label for _, label in tab.LLM_SORT_OPTIONS] == SORT_LABELS
        assert [value for value, _ in tab.LLM_SORT_OPTIONS] == ["intelligence_index", "arena", "price_input_per_1m", "price_output_per_1m", "context_length", "release_date", "name"]
        assert [label for _, label in tab.LLM_FILTER_OPTIONS] == FILTER_LABELS

    def test_the_search_reads_name_and_creator(self):
        names = lambda rows: [SHORT[row["id"]] for row in rows]  # noqa: E731
        assert names(tab._filter_models(MODELS, "claude")) == ["Claude"]
        assert names(tab._filter_models(MODELS, "moonshot")) == ["Kimi"]  # the creator, not the name
        assert names(tab._filter_models(MODELS, "GEMINI")) == ["Gemini"]  # case does not matter
        assert tab._filter_models(MODELS, "nada de nada") == []
        assert tab._filter_models(MODELS, None) == MODELS

    def test_the_open_weights_filter(self):
        names = lambda rows: [SHORT[row["id"]] for row in rows]  # noqa: E731
        assert names(tab._filter_models(MODELS, "", "open")) == ["Gemini", "DeepSeek", "Kimi"]
        assert names(tab._filter_models(MODELS, "", "proprietary")) == ["Claude", "GPT", "Auto"]
        assert names(tab._filter_models(MODELS, "", "all")) == ["Claude", "Gemini", "GPT", "DeepSeek", "Kimi", "Auto"]
        assert names(tab._filter_models(MODELS, "", None)) == names(tab._filter_models(MODELS, "", "all"))  # what the browser sends when nothing is chosen

    def test_the_table_shows_the_top_100_and_says_so(self):
        many = [_model(f"vendor/model-{n:03d}", f"Vendor: Model {n:03d}", "vendor", intelligence_index=100.0 - n) for n in range(120)]
        body = tab._build_llm_leaderboard_body({**LEADERBOARD, "models": many})
        (table,) = [node for node in body if type(node).__name__ == "Div" and _headers(node)]
        assert len(_rows(table)) == 100 and _rows(table)[0][1] == "Vendor: Model 000"
        assert "Mostrando 100 de 120 modelos" in _texts(body)

    def test_the_count_line_without_a_cut(self):
        assert tab._count_models(6) in _texts(tab._build_llm_leaderboard_body(LEADERBOARD))

    def test_no_model_matches_says_so(self):
        body = tab._build_llm_leaderboard_body(LEADERBOARD, search="zzz")
        assert _texts(body)[0] == "Ningún modelo coincide con el filtro actual."
        assert not _headers(body)


# --- the cards and the credits -------------------------------------------------------------------------


class TestLlmCardsAndCredits:
    def test_the_cards_count_what_the_file_holds(self):
        cards = [_text(node) for node in _nodes(tab._build_llm_cards(MODELS)) if type(node).__name__ == "Card"]
        assert cards == [
            "Modelos en total 6",
            "Con puntuación 4",
            "Pesos abiertos 3",
            "Propietarios 3",
            "Mejor inteligencia Anthropic: Claude Fable 5.2 71,3",
            "Mejor en Arena Google: Gemini 4 Carbon 1.539",
        ]

    def test_without_a_scored_model_the_best_cards_say_so(self):
        text = _text(tab._build_llm_cards([DEEPSEEK, AUTO]))
        assert "Mejor inteligencia —" in text and "Mejor en Arena —" in text
        assert text.count("—") == 2

    def test_the_credits_line_under_the_table(self):
        body = tab._build_llm_leaderboard_body(LEADERBOARD)
        assert tab.LLM_CREDITS == LLM_CREDITS
        assert LLM_CREDITS in _text(body)
        links = [node.href for node in _nodes(body) if type(node).__name__ == "A"]
        assert links == ["https://openrouter.ai/models", "https://lmarena.ai", "https://models.dev"]

    def test_the_credits_stay_when_nothing_matches(self):
        assert LLM_CREDITS in _text(tab._build_llm_leaderboard_body(LEADERBOARD, search="zzz"))


# --- the image arena ------------------------------------------------------------------------------------


class TestImageArena:
    def test_the_columns_with_the_price_where_it_is_known(self):
        assert _headers(tab._build_arena_image_table(IMAGE["models"])) == ["#", "Modelo", "Organización", "Licencia", "Arena ELO", "Votos", "Precio por imagen"]
        leader, flux, grok = _rows(tab._build_arena_image_table(IMAGE["models"]))
        assert leader[:6] == ["🥇", "GPT-Image-2.5 Sunburst", "openai", "Propietaria", "1.430", "83.564"] and leader[6] == "—"
        assert flux[:7] == ["🥈", "FLUX.2 [max]", "bfl", "Propietaria", "1.411", "400", "—"]
        assert grok == ["🥉", "Grok Imagine Image 2.0", "xai", "Propietaria", "1.400", "5.000", "$0.0100"]
        # A licence's own name stays as LMArena writes it.
        assert _rows(tab._build_arena_image_table([{**IMAGE["models"][0], "license": "Apache 2.0"}]))[0][3] == "Apache 2.0"

    def test_no_price_column_when_no_price_is_known(self):
        models = [{**model, "price_per_image": None} for model in IMAGE["models"]]
        assert _headers(tab._build_arena_image_table(models)) == ["#", "Modelo", "Organización", "Licencia", "Arena ELO", "Votos"]

    def test_the_leader_card_the_published_date_and_the_line_about_rankings(self):
        with pytest.MonkeyPatch.context() as monkeypatch:
            monkeypatch.setattr(tab, "_load_json_file", lambda name: IMAGE if name == "arena_image_latest.json" else {})
            section = tab._render_arena_image_section()
        text = _text(section)
        for expected in ("🎨 Arena de imagen", "Publicado: 29 nov 2026", "Modelos en total 3", "Líder de la arena GPT-Image-2.5 Sunburst ELO 1.430", "Con precio por imagen 1", "Arena: LMArena (CC BY 4.0) · Precios por imagen: OpenRouter"):
            assert expected in text, expected
        assert "No hay clasificación de calidad ni de alineación" in text
        assert "2026-12-01" not in text  # the board's date, not the file's

    def test_the_table_comes_before_the_line_about_rankings_and_the_credits(self):
        with pytest.MonkeyPatch.context() as monkeypatch:
            monkeypatch.setattr(tab, "_load_json_file", lambda name: IMAGE if name == "arena_image_latest.json" else {})
            children = list(tab._render_arena_image_section().children)
        kinds = ["table" if _headers(child) else _text(child)[:22] for child in children]
        table = kinds.index("table")
        assert _text(children[table + 1]).startswith("No hay clasificación de calidad ni de alineación")
        assert _text(children[table + 2]).startswith("Arena: LMArena (CC BY 4.0)")
        assert all(_headers(child) == [] for child in children[table + 1 :])  # nothing but the two lines after the table


# --- the Arena table of the community section ----------------------------------------------------------


class TestArenaTable:
    def test_the_columns_and_the_cells(self):
        assert _headers(tab._build_arena_table(SCORES["scores"])) == ["#", "Modelo", "Organización", "Licencia", "Arena", "Votos", "Programación", "Matemáticas"]
        gemini, ernie, longcat = _rows(tab._build_arena_table(SCORES["scores"]))
        assert gemini == ["🥇", "Gemini 4 Carbon (High)", "google", "Propietaria", "1.539", "4.255", "1.520", "1.501"]
        assert ernie == ["38", "ERNIE 5.1", "baidu", "Propietaria", "1.441", "2.100", "—", "—"]
        # A model that only the coding and math boards list has no place in the general one.
        assert longcat == ["—", "LongCat-Flash-Chat", "meituan", "—", "—", "—", "1.399", "1.389"]

    def test_the_header_says_when_the_board_was_published_not_when_the_file_was_written(self):
        with pytest.MonkeyPatch.context() as monkeypatch:
            monkeypatch.setattr(tab, "_load_json_file", lambda name: SCORES if name == "llm_leaderboard.json" else {})
            section = tab._render_community_leaderboard_section()
        text = _text(section)
        assert "Publicado: 22 nov 2026" in text
        assert "2026-12-01" not in text and "Última actualización" not in text
        for expected in ("🌐 Ranking comunitario de LLM", "Modelos en la tabla 3", "En la clasificación general 2 de 427", "Con modelo en OpenRouter 1", "Arena: LMArena (CC BY 4.0)"):
            assert expected in text, expected

    def test_when_the_general_board_is_missing_the_file_still_renders(self):
        # A run whose overall board failed writes no size for it (seen live: LMArena answered 504 and 502).
        without_size = {**SCORES, "board_size": None, "scores": SCORES["scores"][2:]}
        with pytest.MonkeyPatch.context() as monkeypatch:
            monkeypatch.setattr(tab, "_load_json_file", lambda name: without_size)
            text = _text(tab._render_community_leaderboard_section())
        assert "En la clasificación general 0" in text and " de " not in text.split("En la clasificación general")[1].split("Con modelo")[0]
        assert "Publicado: 22 nov 2026" in text

    def test_the_file_of_the_retired_source_is_the_no_data_state(self):
        """Production holds the old ``llm_leaderboard.json`` (a Space frozen on 2025-08-04: MT-bench and MMLU columns, no Arena rating, no publication date) until the new ETL's first successful fetch rewrites it. It names models and says nothing this table shows: the placeholder says what to run, where rows of empty cells would say nothing."""
        retired = {
            "source": "lmarena-ai/arena-leaderboard",
            "fetched_at": "2026-08-10T02:11:54+00:00",
            "scores_count": 2,
            "scores": [
                {"rank": 1, "model": "GPT-4-1106-preview", "mt_bench": 10.2, "mmlu": 88.4, "license": "Proprietary", "organization": "OpenAI"},
                {"rank": 2, "model": "GPT-4-0613", "mt_bench": 9.8, "mmlu": 87.1, "license": "Proprietary", "organization": "OpenAI"},
            ],
            "pricing_count": 0,
            "pricing": [],
        }
        with pytest.MonkeyPatch.context() as monkeypatch:
            monkeypatch.setattr(tab, "_load_json_file", lambda name: retired)
            tree = tab._render_community_leaderboard_section()
            text = _text(tree)
        assert "Ranking comunitario de LLM: sin datos" in text and _command(tree) == ETL_COMMAND and "No necesita ninguna clave." in text
        assert "GPT-4-1106-preview" not in text and "Modelos en la tabla" not in text
        assert tab._rates_anything(SCORES["scores"]) and tab._rates_anything(SCORES["scores"][2:])  # a run whose general board failed still rates something

    def test_no_pricing_subtab_and_no_pricing_table(self):
        with pytest.MonkeyPatch.context() as monkeypatch:
            monkeypatch.setattr(tab, "_load_json_file", lambda name: SCORES)
            assert "community-leaderboard-tabs" not in _ids(tab._render_community_leaderboard_section())
        assert not hasattr(tab, "_build_pricing_table")


# --- no data: the placeholder, and what is logged -------------------------------------------------------


class TestNoData:
    @pytest.mark.parametrize(
        ("render", "title"),
        [
            (lambda: tab._render_llm_leaderboard_section(), "🤖 Ranking de LLM"),
            (lambda: tab._render_arena_image_section(), "🎨 Arena de imagen"),
            (lambda: tab._render_community_leaderboard_section(), "🌐 Ranking comunitario de LLM"),
        ],
    )
    def test_the_placeholders_name_the_etl_and_say_no_key_is_needed(self, render, title):
        with pytest.MonkeyPatch.context() as monkeypatch:
            monkeypatch.setattr(tab, "_load_json_file", lambda name: {})
            tree = render()
            text = _text(tree)
        assert f"{title}: sin datos" in text and "No necesita ninguna clave." in text
        assert _command(tree) == ETL_COMMAND
        for forbidden in ("Artificial Analysis", "artificial_analysis", "API_KEY", "clave gratuita", ".env"):
            assert forbidden not in text, forbidden

    def test_the_command_wraps_only_after_a_dot_of_its_path(self):
        """A phone is too narrow for the module's path: the line offers a wrap after each dot (``wbr`` is a place to wrap and nothing to copy) and never inside a word, which is where Bootstrap lets ``code`` break."""
        with pytest.MonkeyPatch.context() as monkeypatch:
            monkeypatch.setattr(tab, "_load_json_file", lambda name: {})
            tree = tab._render_llm_leaderboard_section()
        code = _command_code(tree)
        assert [type(node).__name__ for node in code.children] == ["str", "Wbr", "str", "Wbr", "str", "Wbr", "str"]
        assert [node for node in code.children if isinstance(node, str)] == ["python -m src.", "etl.", "benchmarks.", "model_leaderboard_etl"]
        assert code.className == "text-primary d-block" and code.style == {"wordBreak": "normal", "overflowWrap": "normal"}
        assert _command(tree) == ETL_COMMAND == "python -m src.etl.benchmarks.model_leaderboard_etl"
        assert _texts(tab._command_line("uv run ls")) == ["uv run ls"]  # no dot: nothing to split, the command as it came

    def test_a_file_with_no_rows_is_the_no_data_state_too(self):
        with pytest.MonkeyPatch.context() as monkeypatch:
            monkeypatch.setattr(tab, "_load_json_file", lambda name: {**LEADERBOARD, "models": []})
            assert "sin datos" in _text(tab._render_llm_leaderboard_section())

    def test_a_missing_file_logs_nothing_and_an_unreadable_one_exactly_one_warning(self, tmp_path, monkeypatch, caplog):
        monkeypatch.setattr(tab, "get_data_path", lambda *parts: str(tmp_path.joinpath(*parts)))
        folder = tmp_path.joinpath("benchmarks")
        folder.mkdir()
        assert tab._load_leaderboard() == {} and tab._load_arena_image() == {} and tab._load_community_leaderboard() == {}
        assert caplog.records == []
        folder.joinpath(LEADERBOARD_FILE).write_text("{not json", encoding="utf-8")
        folder.joinpath("arena_image_latest.json").write_text("[]", encoding="utf-8")  # JSON, but not the envelope
        with caplog.at_level(logging.WARNING, logger=tab.logger.name):
            assert tab._load_leaderboard() == {} and tab._load_arena_image() == {}
        warnings = [record for record in caplog.records if record.levelno == logging.WARNING]
        assert len(warnings) == 2, [record.getMessage() for record in caplog.records]
        assert LEADERBOARD_FILE in warnings[0].getMessage() and "arena_image_latest.json" in warnings[1].getMessage()

    def test_the_files_are_read_through_get_data_path(self, tmp_path, monkeypatch):
        seen = []

        def fake_get_data_path(*parts):
            seen.append(parts)
            return str(tmp_path.joinpath(*parts))

        monkeypatch.setattr(tab, "get_data_path", fake_get_data_path)
        tmp_path.joinpath("benchmarks").mkdir()
        tmp_path.joinpath("benchmarks", LEADERBOARD_FILE).write_text(json.dumps(LEADERBOARD), encoding="utf-8")
        tmp_path.joinpath("benchmarks", "llm_leaderboard.json").write_text(json.dumps(SCORES), encoding="utf-8")
        tmp_path.joinpath("benchmarks", "arena_image_latest.json").write_text(json.dumps(IMAGE), encoding="utf-8")
        assert tab._load_leaderboard()["count"] == 6 and tab._load_community_leaderboard()["count"] == 3 and tab._load_arena_image()["count"] == 3
        assert sorted(seen) == [("benchmarks", "arena_image_latest.json"), ("benchmarks", "llm_leaderboard.json"), ("benchmarks", LEADERBOARD_FILE)]


# --- the section, the tab and the callback --------------------------------------------------------------


class TestTheSection:
    def test_the_controls_are_always_in_the_page_and_the_first_page_is_drawn_by_the_layout(self):
        with pytest.MonkeyPatch.context() as monkeypatch:
            monkeypatch.setattr(tab, "_load_json_file", lambda name: LEADERBOARD if name == LEADERBOARD_FILE else {})
            section = tab._render_model_leaderboard_section()
        text = _text(section)
        for expected in ("📊 Ranking de modelos", "Última actualización: 1 dic 2026", "Inteligencia, arena, precios, contexto y lanzamiento"):
            assert expected in text, expected
        assert [node.label for node in _by_id(section, SUBTABS).children] == ["🤖 Ranking de LLM", "🎨 Arena de imagen"]
        search = _by_id(section, SEARCH)
        assert search.placeholder == "Buscar en el ranking…" and search.debounce == 400 and search.type == "text"
        assert _by_id(section, SORT).value == "intelligence_index" and _by_id(section, SORT).clearable is False
        assert [option["label"] for option in _by_id(section, SORT).options] == SORT_LABELS
        assert _by_id(section, FILTER).value == "all" and [option["label"] for option in _by_id(section, FILTER).options] == FILTER_LABELS
        assert _headers(_by_id(section, BODY)) == LLM_HEADERS  # the layout draws the table: no callback is needed to open the tab

    def test_without_a_leaderboard_the_controls_are_not_drawn(self):
        with pytest.MonkeyPatch.context() as monkeypatch:
            monkeypatch.setattr(tab, "_load_json_file", lambda name: {})
            section = tab._render_model_leaderboard_section()
        assert SEARCH not in _ids(section) and "sin datos" in _text(section)
        assert [node.label for node in _by_id(section, SUBTABS).children] == ["🤖 Ranking de LLM", "🎨 Arena de imagen"]

    def test_the_whole_tab_and_its_ids(self):
        with pytest.MonkeyPatch.context() as monkeypatch:
            monkeypatch.setattr(tab, "_load_json_file", lambda name: LEADERBOARD if name == LEADERBOARD_FILE else {})
            rendered = tab.render_benchmarks_tab()
        assert [node.label for node in _by_id(rendered, "benchmarks-source-tabs").children] == ["🌐 Ranking comunitario", "🧪 LiveBench", "🆕 Modelos nuevos", "🏆 BridgeBench.ai", "📊 Ranking de modelos"]
        ids = _ids(rendered)
        assert len(ids) == len(set(ids)), [ident for ident in ids if ids.count(ident) > 1]
        for ident in (SEARCH, SORT, FILTER, BODY, SUBTABS, "benchmarks-source-tabs"):
            assert ident in ids, ident

    def test_the_artificial_analysis_code_is_gone(self):
        for name in ("_load_aa_data", "_render_aa_llm_section", "_render_aa_image_section", "_render_artificial_analysis_section", "_build_aa_llm_table", "_build_aa_image_table", "update_aa_llm_table"):
            assert not hasattr(tab, name), name
        source = inspect.getsource(tab)
        for forbidden in ("artificial_analysis_etl", "ARTIFICIAL_ANALYSIS_API_KEY", "llm_leaderboard_etl", "aa-llm", "aa-image"):
            assert forbidden not in source, forbidden


class TestTheCallback:
    def _callbacks(self) -> tuple[dash.Dash, dict]:
        app = _app()
        return app, next(cb for cb in app._callback_list if BODY in cb["output"])

    def test_one_callback_for_one_output_with_the_three_inputs_and_no_initial_call(self):
        app, listed = self._callbacks()
        assert len(app._callback_list) == 1 and list(app.callback_map) == [f"{BODY}.children"]
        assert listed["output"] == f"{BODY}.children" and listed["prevent_initial_call"] is True
        (spec,) = app.callback_map.values()
        assert [entry["id"] for entry in spec["inputs"]] == [SEARCH, SORT, FILTER]
        assert spec["state"] == []

    def test_the_view_answers_the_endpoint_the_way_the_browser_calls_it(self):
        app, cb = self._callbacks()
        with pytest.MonkeyPatch.context() as monkeypatch:
            monkeypatch.setattr(tab, "_load_json_file", lambda name: LEADERBOARD if name == LEADERBOARD_FILE else {})
            page = json.dumps(_call(app, cb, _view_inputs("claude"), [f"{SEARCH}.value"]), ensure_ascii=False)
        assert "Anthropic: Claude Fable 5.2" in page and "Kimi K3" not in page and "Modelo" in page

    def test_the_callback_draws_the_same_page_the_painter_draws(self):
        app, cb = self._callbacks()
        (spec,) = app.callback_map.values()
        update = spec["callback"].__wrapped__
        with pytest.MonkeyPatch.context() as monkeypatch:
            monkeypatch.setattr(tab, "_load_json_file", lambda name: LEADERBOARD if name == LEADERBOARD_FILE else {})
            from_endpoint = re.sub(r"\s+", " ", _text_json(_call(app, cb, _view_inputs("", "price_input_per_1m", "open"), [f"{SORT}.value"])[BODY]["children"])).strip()
            painted = _text(tab._build_llm_leaderboard_body(LEADERBOARD, search="", sort_by="price_input_per_1m", filter_open="open"))
            direct = _text(update("", "price_input_per_1m", "open"))
        assert from_endpoint == painted == direct
        assert "DeepSeek: DeepSeek V4" in direct and "Claude" not in direct and "Kimi" in direct

    def test_what_the_callback_answers_when_there_is_nothing(self):
        app, _ = self._callbacks()
        (spec,) = app.callback_map.values()
        update = spec["callback"].__wrapped__
        with pytest.MonkeyPatch.context() as monkeypatch:
            monkeypatch.setattr(tab, "_load_json_file", lambda name: {})
            answer = update("", "intelligence_index", "all")
            assert "sin datos" in _text(answer) and _command(answer) == ETL_COMMAND
            monkeypatch.setattr(tab, "_load_json_file", lambda name: (_ for _ in ()).throw(RuntimeError("boom")))
            assert _text(update("", "intelligence_index", "all")) == "Error al actualizar el ranking: RuntimeError: boom"  # the type before the message (T-410)
