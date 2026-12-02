"""Unit tests for the CoinGecko markets ETL + Markets tab (T-043), and its language (T-248)."""

import json
import re

from src.etl.markets import coingecko_etl
from src.web.dashboard.components import markets_tab


class _FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


_COIN = {
    "id": "bitcoin",
    "symbol": "btc",
    "name": "Bitcoin",
    "market_cap_rank": 1,
    "current_price": 79868,
    "market_cap": 1602656104942,
    "total_volume": 30509341580,
    "price_change_percentage_24h_in_currency": 2.105,
    "price_change_percentage_7d_in_currency": -1.2,
    "high_24h": 80475,
    "low_24h": 77648,
    "ath": 126080,
    "ath_change_percentage": -36.65,
}


def test_normalization(monkeypatch):
    monkeypatch.setattr(coingecko_etl.requests, "get", lambda *a, **kw: _FakeResponse([_COIN]))
    records = coingecko_etl.fetch_markets()
    r = records[0]
    assert r["rank"] == 1 and r["symbol"] == "BTC"
    assert r["change_24h_pct"] == 2.105 and r["change_7d_pct"] == -1.2
    assert r["price_usd"] == 79868


def test_skips_coin_without_id(monkeypatch):
    monkeypatch.setattr(coingecko_etl.requests, "get", lambda *a, **kw: _FakeResponse([_COIN, {"name": "ghost"}]))
    assert len(coingecko_etl.fetch_markets()) == 1


# ---------- numbers: the glossary (comma decimal, dot thousands), except dollars, which keep the format of the source ----------


def test_fmt_usd_compact():
    """The Spanish scale (T-292): a billón is 10¹², and 10⁹ is named in full, because «B» reads as billones in Spanish."""
    assert markets_tab._fmt_usd(1602656104942) == "$1.60B"
    assert markets_tab._fmt_usd(30509341580) == "$30.51 mil M"
    assert markets_tab._fmt_usd(2_400_000) == "$2.40M"
    assert markets_tab._fmt_usd(79_868) == "$79.87K"
    assert markets_tab._fmt_usd(79868.5, compact=False) == "$79,868.50"
    assert markets_tab._fmt_usd(None) == "—"


def test_the_english_scale_is_gone():
    """No «T» (a trillion is 10¹² in English, a trillón is 10¹⁸ in Spanish) and no «B» under a billón."""
    scale = markets_tab.USD_SCALE

    assert [suffix for _, suffix in scale] == ["B", " mil M", "M", "K"]
    assert markets_tab._fmt_usd(999_994_000_000) == "$999.99 mil M"
    assert markets_tab._fmt_usd(999_999_999_999) == "$1.00B"  # what rounds to 1,000.00 of a unit is the next unit
    assert markets_tab._fmt_usd(1_000_000_000_000) == "$1.00B"
    assert markets_tab._fmt_usd(999.996) == "$1.00K"


def test_the_tab_explains_its_abbreviations(tmp_path, monkeypatch):
    coins = [dict(_COIN, market_cap_usd=1602656104942, volume_24h_usd=30509341580)]
    shown = _shown(_tab(tmp_path, monkeypatch, coins))

    assert markets_tab.ABBREVIATIONS_ES in shown
    assert "$1.60B" in shown and "$30.51 mil M" in shown  # the capitalization and the volume of the row
    assert markets_tab.ABBREVIATIONS_ES not in _shown(_tab(tmp_path / "empty", monkeypatch))  # nothing to explain without data


def test_fmt_pct_signed():
    assert markets_tab._fmt_pct(2.105) == "+2,10%"  # float repr of 2.105 rounds down
    assert markets_tab._fmt_pct(-1.2) == "-1,20%"
    assert markets_tab._fmt_pct(None) == "—"


def test_fmt_share_has_no_sign():
    assert markets_tab._fmt_share(67.364) == "67,36%"
    assert markets_tab._fmt_share(None) == "—"


def test_only_dollars_keep_the_english_separators():
    """A percentage or an amount of coins is not a price: it takes the dashboard's comma. Prices stay as CoinGecko gives them."""
    assert markets_tab._fmt_amount(1234567.25) == "1.234.567,25"
    assert markets_tab._fmt_pct(1234.5) == "+1234,50%"
    assert markets_tab._fmt_share(56.1) == "56,10%"
    assert markets_tab._fmt_price(43000.5) == "$43,000.50"
    assert markets_tab._fmt_price(0.000021) == "$0.000021"
    assert markets_tab._fmt_signed_usd(1234.5) == "+$1,234.50"


def test_summary_cards_give_the_dominance_no_sign():
    coins = [dict(_COIN, market_cap_usd=60), dict(_COIN, id="ethereum", symbol="ETH", name="Ethereum", market_cap_usd=40)]

    texts = _texts(markets_tab._render_summary_cards(coins))

    assert texts[:4] == ["$100.00", "Capitalización (top 50)", "60,00%", "Dominio de BTC"]  # a share, not a rise of 60%
    assert [text for text in texts if text.startswith(("Mejor", "Peor"))] == ["Mejor en 24 h", "Peor en 24 h"]


def _texts(node):
    """Every string and number a Dash component tree shows, in document order."""
    if isinstance(node, str):
        return [node]
    if isinstance(node, (int, float)):
        return [str(node)]
    if isinstance(node, (list, tuple)):
        return [text for child in node for text in _texts(child)]
    children = getattr(node, "children", None)
    return _texts(children) if children is not None else []


def _shown(node):
    """What the tab shows: the children, and the props that show as text (a table header, a placeholder, a tooltip)."""
    if isinstance(node, (str, int, float)):
        return _texts(node)
    if isinstance(node, (list, tuple)):
        return [text for child in node for text in _shown(child)]
    children = getattr(node, "children", None)
    texts = _shown(children) if children is not None else []
    for prop in ("header", "placeholder", "title"):
        value = getattr(node, prop, None)
        if value is not None:
            texts.extend(_shown(value))
    return texts


def _tab(tmp_path, monkeypatch, coins=None):
    """The tab, its data (when given) under a temporary project root."""
    if coins is not None:
        data_dir = tmp_path / "data" / "markets"
        data_dir.mkdir(parents=True)
        (data_dir / "coingecko_latest.json").write_text(json.dumps(coins), encoding="utf-8")
    monkeypatch.setattr(markets_tab, "get_project_root", lambda: str(tmp_path))
    return markets_tab.render_markets_tab()


def test_tab_renders_with_data(tmp_path, monkeypatch):
    layout = _tab(tmp_path, monkeypatch, [_COIN])

    assert "Capitalización (top 50)" in str(layout)
    assert "Bitcoin" in str(layout)


# ---------- language (T-248): the glossary of wave 7 ----------

ENGLISH_LEFT = ("Coin", "Market Cap", "Dominance", "ATH", "keyless", "No market data", "Run the", "24h", "7d", "P/L")  # not «CoinGecko»: a source name


def test_the_table_headers_follow_the_glossary(tmp_path, monkeypatch):
    shown = _shown(_tab(tmp_path, monkeypatch, [_COIN]))

    wanted = ("Moneda", "Precio", "24 h", "7 d", "Capitalización", "Volumen 24 h", "vs máximos históricos")
    english = ("Coin", "Market Cap", "BTC Dominance", "vs ATH", "24h", "7d")
    assert list(wanted) == [text for text in shown if text in wanted + english]
    assert "Top 50 criptomonedas por capitalización — CoinGecko (sin clave), refresco cada 2 h con el orquestador." in shown


def test_nothing_in_english_is_left_with_or_without_data(tmp_path, monkeypatch):
    """«Markets» is the name of the tab, and Bitcoin is a coin: names stay. The interface does not."""
    for case, coins in (("with", [_COIN]), ("without", None)):
        shown = _shown(_tab(tmp_path / case, monkeypatch, coins))

        left = [word for word in ENGLISH_LEFT if any(re.search(rf"(?<![A-Za-z]){re.escape(word)}(?![A-Za-z])", text) for text in shown)]
        assert left == [], f"{case} data: English left: {left}"


def test_the_empty_state_is_in_spanish(tmp_path, monkeypatch):
    shown = _shown(_tab(tmp_path, monkeypatch))

    assert "Sin datos de mercados todavía. Ejecuta el ETL de CoinGecko (`uv run python -m src.etl.markets.coingecko_etl`)." in shown
    assert [text for text in shown if text.startswith(("Capitalización", "Dominio", "Mejor", "Peor"))] == ["Capitalización (top 50)", "Dominio de BTC", "Mejor en 24 h", "Peor en 24 h"]


def test_tab_registered_in_app():
    from src.web.dashboard.app import _TAB_RENDERERS

    assert _TAB_RENDERERS.get("tab-markets") is markets_tab.render_markets_tab
