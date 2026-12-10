"""Unit tests for the alphaXiv hot papers ETL (T-356): the keyed «Hot» feed of 30 days over its MCP API, faked.

No test reaches alphaXiv: the API answers through fixtures, and every write lands in pytest's ``tmp_path``
(the autouse fixture of ``Tests/etl/conftest.py``). The request shape is the one alphaXiv's own MCP docs
describe: one ``tools/call`` of ``get_hot_feed`` over ``https://api.alphaxiv.org/mcp/v1`` with
``Authorization: Bearer``.
"""

import json
import logging
import sys
from pathlib import Path

import pytest
import requests

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from deployment import deploy  # noqa: E402
from src.etl.arxiv import alphaxiv_hot_etl as axh  # noqa: E402
from src.exceptions.etl import ETLError  # noqa: E402

PAPER_ID = "2611.41696"


def _paper(paper_id=PAPER_ID, **extra):
    """One entry of the feed as the API answers it: a stable identifier, nothing else."""
    entry = {"universal_paper_id": paper_id}
    entry.update(extra)
    return entry


def _payload(papers):
    return {"papers": papers}


def _result(payload, structured=True):
    content = [{"type": "text", "text": json.dumps(payload)}]
    return {"structuredContent": payload, "content": content} if structured else {"content": content}


def _answer(payload=None, structured=True, **extra):
    """A JSON-RPC answer of the MCP server carrying ``papers``; ``extra`` replaces parts of it."""
    answer = {"jsonrpc": "2.0", "id": 1, "result": _result(payload if payload is not None else _payload([_paper()]), structured)}
    answer.update(extra)
    return answer


class _Response:
    def __init__(self, body, status_code=200, content_type="application/json"):
        self.text = body if isinstance(body, str) else json.dumps(body)
        self.status_code = status_code
        self.headers = {"Content-Type": content_type}

    def json(self):
        return json.loads(self.text)

    def raise_for_status(self):
        if self.status_code >= 400:
            raise axh.requests.HTTPError(f"{self.status_code} for the alphaXiv API", response=self)


def _feed(*papers):
    """The module's request replaced: one POST answered with ``papers``, and the call remembered."""

    def install(monkeypatch, body=None, **response_kwargs):
        calls = []

        def fake_post(url, **kwargs):
            calls.append((url, kwargs))
            return _Response(body if body is not None else _answer(_payload(list(papers))), **response_kwargs)

        monkeypatch.setattr(axh.requests, "post", fake_post)
        return calls

    return install


# --- reading the answer ---


def test_the_feed_is_read_from_the_structured_content():
    papers = axh.feed_papers(_answer(_payload([_paper(), _paper("2612.00001")])))
    assert [paper["universal_paper_id"] for paper in papers] == [PAPER_ID, "2612.00001"]


def test_the_feed_is_read_from_the_text_content_when_there_is_no_structured_one():
    papers = axh.feed_papers(_answer(_payload([_paper()]), structured=False))
    assert [paper["universal_paper_id"] for paper in papers] == [PAPER_ID]


def test_an_sse_body_is_read_from_its_last_data_line():
    body = "event: message\ndata: " + json.dumps(_answer()) + "\n\n"
    answer = axh.json_rpc_answer(_Response(body, content_type="text/event-stream"))
    assert axh.feed_papers(answer)[0]["universal_paper_id"] == PAPER_ID


def test_an_answer_that_is_not_json_fails_with_the_module_s_own_words():
    with pytest.raises(ETLError, match="is not JSON"):
        axh.json_rpc_answer(_Response("<html>Just a moment...</html>"))


def test_an_error_of_the_api_fails_the_run():
    answer = _answer(**{"error": {"code": -32001, "message": "quota exceeded"}})
    with pytest.raises(ETLError, match="the API answered error -32001"):
        axh.feed_papers(answer)


@pytest.mark.parametrize(
    "answer",
    [
        _answer(**{"result": None}),
        _answer(**{"result": {}}),
        _answer(**{"result": {"content": []}}),
        _answer(**{"result": _result(_payload([_paper()]), structured=False) | {"content": [{"type": "text", "text": "not json"}]}}),
        _answer({"entries": [_paper()]}),
        _answer({"papers": "2611.41696"}),
    ],
    ids=["no result", "empty result", "no content", "text that is not json", "no papers", "papers that are no list"],
)
def test_an_answer_of_another_shape_fails_the_run(answer):
    with pytest.raises(ETLError):
        axh.feed_papers(answer)


def test_entries_without_an_identifier_are_left_out():
    papers = axh.feed_papers(_answer(_payload([_paper(), {"title": "no id"}, "2612.00002"])))
    assert [paper["universal_paper_id"] for paper in papers] == [PAPER_ID]


# --- the request ---


def test_the_request_is_one_post_with_the_key_in_its_header(monkeypatch):
    calls = _feed(_paper())(monkeypatch)
    papers = axh.fetch_hot_feed("the-key")
    assert [paper["universal_paper_id"] for paper in papers] == [PAPER_ID]
    ((url, kwargs),) = calls  # one request, no retries of the module's own
    assert url == axh.MCP_URL
    headers = kwargs["headers"]
    assert headers["Authorization"] == "Bearer the-key"
    assert kwargs["json"] == {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": axh.HOT_FEED_TOOL, "arguments": {"limit": axh.FEED_LIMIT}}}
    assert kwargs["timeout"] == axh.REQUEST_TIMEOUT_SECONDS


def test_a_failed_request_propagates(monkeypatch):
    def refusing(url, **kwargs):
        raise requests.ConnectionError("the network is down")

    monkeypatch.setattr(axh.requests, "post", refusing)
    with pytest.raises(requests.ConnectionError):  # never caught into an empty list
        axh.fetch_hot_feed("the-key")


def test_a_refused_request_propagates(monkeypatch):
    _feed(_paper())(monkeypatch, status_code=401)
    with pytest.raises(axh.requests.HTTPError):
        axh.fetch_hot_feed("the-key")


def test_no_line_of_the_module_names_the_key():
    """The key travels in a header, and no message of the module quotes it (the form of T-397)."""
    module_source = Path(axh.__file__).read_text(encoding="utf-8")
    assert "the-key" not in module_source and axh.ENV_KEY in module_source


# --- the record ---


def test_a_record_carries_the_shape_the_trending_etl_writes():
    (record,) = [axh.paper_record(entry, "2026-12-10T15:40:00+00:00") for entry in [_paper()]]
    assert record == {
        "source": "alphaxiv_hot",
        "source_category": "trending_research",
        "id": "https://arxiv.org/abs/2611.41696",
        "link": "https://www.alphaxiv.org/abs/2611.41696",
        "arxiv_id": "2611.41696",
        "title": "",
        "summary": "",
        "authors": [],
        "published": "",
        "upvotes": 0,
        "views": 0,
        "fetched_at": "2026-12-10T15:40:00+00:00",
        "platform": "alphaxiv",
        "content_type": "research_paper",
        "language": "en",
        "region": "global",
    }


def test_an_entry_that_is_not_an_arxiv_paper_links_to_alphaxiv_itself():
    (record,) = [axh.paper_record(_paper("deepmind-media:gemma/cellgemma-report"), "2026-12-10T15:40:00+00:00")]
    assert record["arxiv_id"] == ""
    assert record["id"] == record["link"] == "https://www.alphaxiv.org/abs/deepmind-media:gemma/cellgemma-report"


# --- the skip without a key ---


def test_without_a_key_it_skips_with_one_line_and_writes_nothing(monkeypatch, tmp_path, caplog):
    monkeypatch.delenv(axh.ENV_KEY, raising=False)
    with caplog.at_level(logging.INFO, logger="src.etl.arxiv.alphaxiv_hot_etl"):
        axh.main()  # returns: the exit code stays 0
    lines = [record for record in caplog.records if record.levelno == logging.INFO]
    assert len(lines) == 1 and "not set" in lines[0].getMessage() and axh.ENV_KEY in lines[0].getMessage()
    assert not (tmp_path / "data").exists()  # not one file, not one folder: not even the ETL was built


# --- the run ---


def test_a_run_writes_the_latest_file_next_to_the_trending_one(monkeypatch, tmp_path):
    monkeypatch.setenv(axh.ENV_KEY, "the-key")
    _feed(_paper(), _paper("2612.00001"), _paper("2612.00002"))(monkeypatch)
    axh.AlphaxivHotETL(max_retries=0, retry_delay=0).run()
    records = json.loads((tmp_path / "data" / "arxiv" / axh.OUTPUT_FILENAME).read_text(encoding="utf-8"))
    assert [record["arxiv_id"] for record in records] == [PAPER_ID, "2612.00001", "2612.00002"]
    dated = list((tmp_path / "data" / "alphaxiv_hot" / "output").glob(f"{axh.ETL_NAME}_2*.json"))
    assert len(dated) == 1 and json.loads(dated[0].read_text(encoding="utf-8")) == records  # the dated copy of the run
    assert (tmp_path / "data" / "alphaxiv_hot" / "output" / "run_summary_latest.json").is_file()


def test_the_stamp_of_a_run_names_utc_with_its_zone(monkeypatch, tmp_path):
    from datetime import datetime

    monkeypatch.setenv(axh.ENV_KEY, "the-key")
    _feed(_paper())(monkeypatch)
    monkeypatch.setattr(axh, "utc_now", lambda: datetime(2026, 12, 6, 12, 0))
    axh.AlphaxivHotETL(max_retries=0, retry_delay=0).run()
    records = json.loads((tmp_path / "data" / "arxiv" / axh.OUTPUT_FILENAME).read_text(encoding="utf-8"))
    assert {record["fetched_at"] for record in records} == {"2026-12-06T12:00:00+00:00"}


def test_a_success_with_zero_records_fails_and_leaves_the_previous_file(monkeypatch, tmp_path):
    previous = tmp_path / "data" / "arxiv" / axh.OUTPUT_FILENAME
    previous.parent.mkdir(parents=True)
    previous.write_text('[{"arxiv_id": "yesterday"}]', encoding="utf-8")
    monkeypatch.setenv(axh.ENV_KEY, "the-key")
    _feed()(monkeypatch, body=_answer(_payload([])))
    with pytest.raises(ETLError, match="answered with no papers"):
        axh.AlphaxivHotETL(max_retries=0, retry_delay=0).run()
    assert previous.read_text(encoding="utf-8") == '[{"arxiv_id": "yesterday"}]'
    assert not list((tmp_path / "data" / "alphaxiv_hot" / "output").glob(f"{axh.ETL_NAME}_2*.json"))


# --- the wiring: the watcher reads the file, the cycle runs the script, the key travels ---


def test_the_file_the_etl_writes_is_the_one_the_watcher_reads():
    from src.watchers.data_freshness_watcher import SOURCE_FILES

    (entry,) = [entry for entry in SOURCE_FILES if entry["key"] == "alphaxiv_hot"]
    assert entry["path"] == f"arxiv/{axh.OUTPUT_FILENAME}"
    assert entry["warn_hours"] == 30 and entry["critical_hours"] == 168


def test_the_script_is_in_the_cycle_next_to_the_trending_one():
    import run_all_etl_orchestrator as orch

    script = "src/etl/arxiv/alphaxiv_hot_etl.py"
    assert script in orch.ETL_SCRIPTS
    assert orch.ETL_SCRIPTS.index("src/etl/arxiv/alphaxiv_trending_etl.py") < orch.ETL_SCRIPTS.index(script) < orch.ETL_SCRIPTS.index("src/etl/ai_platforms/replicate_models_etl.py")


def test_the_key_travels_to_the_container_and_is_documented():
    assert "ALPHAXIV_API_KEY" in deploy.CONTAINER_ENV_KEYS
    line = next(line for line in (REPO_ROOT / ".env.example").read_text(encoding="utf-8").splitlines() if line.startswith("ALPHAXIV_API_KEY="))
    assert "T-356" in line and line.rstrip() == 'ALPHAXIV_API_KEY=  # alphaXiv API: the keyed Hot feed (T-356)'  # a name and its comment, never a value
