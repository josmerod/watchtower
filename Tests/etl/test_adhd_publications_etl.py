import json
import logging
import os
import xml.etree.ElementTree as ET
from collections.abc import Callable
from pathlib import Path
from unittest.mock import (
    MagicMock,
    call,
    mock_open,  # Requires Python 3.8+ for new_callable in this specific way sometimes.
    patch,
)

import pytest

# Ensure src directory is in path to import ADHDPublicationETL and models
from src.etl.adhd.adhd_publications_etl import (
    EFETCH_URL,
    ESEARCH_URL,
    ADHDPublicationETL,
)
from src.etl.base import ETLError  # What BaseETL.run() raises once a stage has used its retries
from src.models.adhd import ADHDPublication  # Import the Pydantic model
from Tests.etl import etl_log_types_support as s

# Sample XML Data
SAMPLE_ESEARCH_XML = """<?xml version="1.0" encoding="UTF-8" ?>
<eSearchResult>
    <Count>2</Count>
    <RetMax>2</RetMax>
    <RetStart>0</RetStart>
    <QueryKey>1</QueryKey>
    <WebEnv>NCID_1_123456789_130.14.22.107_9001_1604016997_1727487202_0MetA0_S_MegaStore_F_1</WebEnv>
    <IdList>
        <Id>30000001</Id>
        <Id>30000002</Id>
    </IdList>
    <TranslationSet/>
    <TranslationStack>
        <TermSet>
            <Term>"ADHD"[All Fields]</Term>
            <Field>All Fields</Field>
            <Count>1000</Count>
            <Explode>N</Explode>
        </TermSet>
    </TranslationStack>
</eSearchResult>
"""

SAMPLE_EFETCH_XML = """<?xml version="1.0" encoding="UTF-8" ?>
<PubmedArticleSet>
<PubmedArticle>
    <MedlineCitation Status="MEDLINE" Owner="NLM">
        <PMID Version="1">30000001</PMID>
        <Article PubModel="Print-Electronic">
            <Journal>
                <ISSN IssnType="Electronic">0000-0001</ISSN>
                <JournalIssue CitedMedium="Internet">
                    <Volume>24</Volume>
                    <Issue>1</Issue>
                    <PubDate>
                        <Year>2023</Year>
                        <Month>Jan</Month>
                    </PubDate>
                </JournalIssue>
                <Title>Journal of ADHD Research</Title>
                <ISOAbbreviation>J ADHD Res</ISOAbbreviation>
            </Journal>
            <ArticleTitle>A Study on ADHD Interventions.</ArticleTitle>
            <Abstract>
                <AbstractText>This is an abstract for the first paper on ADHD interventions.</AbstractText>
            </Abstract>
            <AuthorList CompleteYN="Y">
                <Author ValidYN="Y">
                    <LastName>Doe</LastName>
                    <ForeName>John A.</ForeName>
                    <Initials>JA</Initials>
                </Author>
                <Author ValidYN="Y">
                    <LastName>Smith</LastName>
                    <ForeName>Jane B.</ForeName>
                    <Initials>JB</Initials>
                </Author>
            </AuthorList>
            <Language>eng</Language>
            <PublicationTypeList>
            </PublicationTypeList>
        </Article>
        <MedlineJournalInfo>
            <Country>United States</Country>
            <MedlineTA>J ADHD Res</MedlineTA>
            <NlmUniqueID>100000001</NlmUniqueID>
            <ISSNLinking>0000-0001</ISSNLinking>
        </MedlineJournalInfo>
        <PubmedData>
            <History>
                <PubMedPubDate PubStatus="pubmed">
                    <Year>2023</Year>
                    <Month>1</Month>
                    <Day>1</Day>
                </PubMedPubDate>
            </History>
            <PublicationStatus>ppublish</PublicationStatus>
            <ArticleIdList>
                <ArticleId IdType="pubmed">30000001</ArticleId>
                <ArticleId IdType="doi">10.1000/j.jadhdres.2023.001</ArticleId>
            </ArticleIdList>
        </PubmedData>
    </MedlineCitation>
</PubmedArticle>
<PubmedArticle>
    <MedlineCitation Status="MEDLINE" Owner="NLM">
        <PMID Version="1">30000002</PMID>
        <DateCompleted>
            <Year>2023</Year>
            <Month>02</Month>
            <Day>20</Day>
        </DateCompleted>
        <Article PubModel="Print-Electronic">
            <Journal>
                <ISSN IssnType="Electronic">0000-0002</ISSN>
                <JournalIssue CitedMedium="Internet">
                    <Volume>25</Volume>
                    <Issue>2</Issue>
                    <PubDate>
                        <Year>2023</Year>
                        <Month>Feb</Month>
                    </PubDate>
                </JournalIssue>
            </Journal>
            <ArticleTitle>Exploring Genetic Markers in ADHD.</ArticleTitle>
            <Abstract>
                <AbstractText>This abstract explores genetic markers for ADHD.</AbstractText>
            </Abstract>
            <AuthorList CompleteYN="Y">
                <Author ValidYN="Y">
                    <CollectiveName>The ADHD Genetics Consortium</CollectiveName>
                </Author>
            </AuthorList>
            <Language>eng</Language>
        </Article>
        <MedlineJournalInfo>
            <Country>England</Country>
            <MedlineTA>Int J Neurodev Dis</MedlineTA>
            <NlmUniqueID>100000002</NlmUniqueID>
            <ISSNLinking>0000-0002</ISSNLinking>
        </MedlineJournalInfo>
        <PubmedData>
            <History>
                <PubMedPubDate PubStatus="entrez">
                    <Year>2023</Year>
                    <Month>2</Month>
                    <Day>10</Day>
                </PubMedPubDate>
            </History>
            <PublicationStatus>epublish</PublicationStatus>
            <ArticleIdList>
                <ArticleId IdType="pubmed">30000002</ArticleId>
                <ArticleId IdType="doi">10.1001/ijnd.2023.002</ArticleId>
            </ArticleIdList>
        </PubmedData>
    </MedlineCitation>
</PubmedArticle>
</PubmedArticleSet>
"""


@pytest.fixture()
def adhd_etl_instance(tmp_path):
    # Use tmp_path for output_dir to avoid creating files in the project during tests
    # The ADHDPublicationETL constructor now takes 'name' and '**kwargs'
    # We can pass 'output_dir' via kwargs if BaseETL uses it, or let BaseETL default it.
    # For testing, ensuring output_dir is set and doesn't interfere is key.
    # BaseETL likely creates self.output_dir based on self.data_dir_base and self.name.
    # Let's assume BaseETL creates data/<name>/output if no output_dir is given.
    # We just need an instance, the 'load' method isn't tested here.
    instance = ADHDPublicationETL(name="test_adhd_etl")
    # If BaseETL requires an explicit output_dir that it doesn't create from name:
    # instance = ADHDPublicationETL(name="test_adhd_etl", output_dir=str(tmp_path))
    return instance


def mock_requests_get_side_effect(*args, **kwargs):
    mock_response = MagicMock()
    if args[0] == ESEARCH_URL:
        mock_response.status_code = 200
        mock_response.content = SAMPLE_ESEARCH_XML.encode("utf-8")
    elif args[0] == EFETCH_URL:
        mock_response.status_code = 200
        mock_response.content = SAMPLE_EFETCH_XML.encode("utf-8")
    else:
        mock_response.status_code = 404
    return mock_response


@patch("requests.Session.get")
def test_extract_successful_fetch_and_parse(mock_get, adhd_etl_instance):
    mock_get.side_effect = mock_requests_get_side_effect
    extracted_data = adhd_etl_instance.extract()

    assert mock_get.call_count >= 2  # At least one for esearch, one for efetch

    # Verify call arguments for ESEARCH_URL
    esearch_call_args = mock_get.call_args_list[0][1]  # kwargs of the first call
    assert esearch_call_args["params"]["db"] == "pubmed"
    assert 'ADHD OR "Attention Deficit Hyperactivity Disorder"' in esearch_call_args["params"]["term"]
    assert esearch_call_args["timeout"] == (10, 30)  # Set by fetch_url(): until T-359 neither request had one; ten to connect and thirty to read since T-401
    assert esearch_call_args["params"]["tool"] == "watchtower"

    # Verify call arguments for EFETCH_URL (assuming it's the second call)
    efetch_call_args = mock_get.call_args_list[1][1]  # kwargs of the second call
    assert efetch_call_args["params"]["db"] == "pubmed"
    assert efetch_call_args["params"]["WebEnv"] == "NCID_1_123456789_130.14.22.107_9001_1604016997_1727487202_0MetA0_S_MegaStore_F_1"
    assert efetch_call_args["params"]["query_key"] == "1"
    assert efetch_call_args["timeout"] == (10, 30)

    assert isinstance(extracted_data, list)
    assert len(extracted_data) == 2  # Based on SAMPLE_EFETCH_XML

    paper1 = extracted_data[0]
    assert paper1["title"] == "A Study on ADHD Interventions."
    assert paper1["authors"] == ["John A. Doe", "Jane B. Smith"]  # Adjusted based on typical ForeName LastName processing
    assert paper1["pmid"] == "30000001"
    assert paper1["doi"] == "10.1000/j.jadhdres.2023.001"
    assert paper1["url"] == "https://pubmed.ncbi.nlm.nih.gov/30000001/"
    assert paper1["abstract"] == "This is an abstract for the first paper on ADHD interventions."
    assert paper1["publication_date"] == "2023-Jan"  # ETL formats as "YYYY-Mon"

    paper2 = extracted_data[1]
    assert paper2["title"] == "Exploring Genetic Markers in ADHD."
    assert paper2["authors"] == ["The ADHD Genetics Consortium"]
    assert paper2["pmid"] == "30000002"
    assert paper2["doi"] == "10.1001/ijnd.2023.002"
    assert paper2["url"] == "https://pubmed.ncbi.nlm.nih.gov/30000002/"
    # Abstract with labels, ensure they are concatenated
    # The sample XML has a single simple AbstractText for paper 2.
    assert "This abstract explores genetic markers for ADHD." in paper2["abstract"]
    assert paper2["publication_date"] == "2023-Feb"


def test_extract_asks_pubmed_through_the_base_fetch(adhd_etl_instance):
    """Both requests are made by fetch_url(), the base's method: its session, its 30 s timeout and its retries (T-353)."""
    with patch.object(ADHDPublicationETL, "fetch_url", side_effect=mock_requests_get_side_effect) as fetch, patch("requests.get") as module_get:
        assert len(adhd_etl_instance.extract()) == 2

    module_get.assert_not_called()
    assert [called.args[0] for called in fetch.call_args_list] == [ESEARCH_URL, EFETCH_URL]


@patch("time.sleep")
@patch("requests.Session.get")
def test_extract_handles_esearch_api_error(mock_get, mock_sleep, adhd_etl_instance):
    """A failed eSearch request raises out of extract(), as the request raised it, for the base class to fail the run.

    It used to return [] there, and the base class counted the run as an empty one (T-214) for two more cycles. And until T-455
    the module wrote an ERROR line of its own before raising: the stage writes its own line, and a failed run had two. The
    module writes none now: the request's error goes out as it is, its class and its status for the line of the stage.
    """
    mock_response_esearch_error = MagicMock()
    mock_response_esearch_error.status_code = 500
    mock_response_esearch_error.raise_for_status.side_effect = requests.exceptions.HTTPError("API Error")

    # Make the session return the error response only for the esearch call
    def esearch_error_side_effect(*args, **kwargs):
        if args[0] == ESEARCH_URL:
            return mock_response_esearch_error
        # For other calls (like efetch, though it shouldn't be reached), behave normally or raise error
        mock_response_other = MagicMock()
        mock_response_other.status_code = 404
        return mock_response_other

    mock_get.side_effect = esearch_error_side_effect

    with patch.object(adhd_etl_instance.logger, "error") as mock_logger_error, pytest.raises(requests.exceptions.HTTPError, match="API Error") as raised:
        adhd_etl_instance.extract()
    mock_logger_error.assert_not_called()  # one ERROR line per failed run, the stage's (T-455)
    assert raised.value is mock_response_esearch_error.raise_for_status.side_effect  # as the request raised it: never wrapped, never swapped

    assert mock_get.call_count == 3  # The base's fetch makes three attempts on an error status before extract() gives up
    assert mock_sleep.call_count == 2  # With a pause before each retry (patched, so nobody waits)


@patch("time.sleep")
@patch("requests.Session.get")
def test_extract_handles_efetch_api_error(mock_get, mock_sleep, adhd_etl_instance):
    """A failed eFetch request raises out of extract() too, as the request raised it: eSearch answered, but nothing was read of the papers.

    As with eSearch (T-455), the module writes no line of its own: the stage says the failure once.
    """
    mock_response_efetch_error = MagicMock()
    mock_response_efetch_error.status_code = 500
    mock_response_efetch_error.raise_for_status.side_effect = requests.exceptions.HTTPError("API Error")

    def efetch_error_side_effect(*args, **kwargs):
        if args[0] == ESEARCH_URL:  # Successful esearch
            mock_esearch_ok = MagicMock()
            mock_esearch_ok.status_code = 200
            mock_esearch_ok.content = SAMPLE_ESEARCH_XML.encode("utf-8")
            return mock_esearch_ok
        elif args[0] == EFETCH_URL:  # Failed efetch
            return mock_response_efetch_error
        mock_response_other = MagicMock()
        mock_response_other.status_code = 404
        return mock_response_other

    mock_get.side_effect = efetch_error_side_effect

    with patch.object(adhd_etl_instance.logger, "error") as mock_logger_error, pytest.raises(requests.exceptions.HTTPError, match="API Error") as raised:
        adhd_etl_instance.extract()
    mock_logger_error.assert_not_called()  # one ERROR line per failed run, the stage's (T-455)
    assert raised.value is mock_response_efetch_error.raise_for_status.side_effect

    assert mock_get.call_count == 4  # The esearch that worked, then three attempts at eFetch
    assert mock_sleep.call_count == 2


@patch("requests.Session.get")
def test_extract_handles_empty_pmids_from_esearch(mock_get, adhd_etl_instance):
    SAMPLE_ESEARCH_XML_NO_PMIDS = """<?xml version="1.0" encoding="UTF-8" ?>
    <eSearchResult>
        <Count>0</Count>
        <RetMax>0</RetMax>
        <RetStart>0</RetStart>
        <QueryKey>1</QueryKey>
        <WebEnv>WEBENV_NO_PMIDS</WebEnv>
        <IdList/>
    </eSearchResult>
    """

    def no_pmids_side_effect(*args, **kwargs):
        if args[0] == ESEARCH_URL:
            mock_response = MagicMock()
            mock_response.status_code = 200
            mock_response.content = SAMPLE_ESEARCH_XML_NO_PMIDS.encode("utf-8")
            return mock_response
        # Should not reach efetch
        mock_response_other = MagicMock()
        mock_response_other.status_code = 404
        return mock_response_other

    mock_get.side_effect = no_pmids_side_effect

    with patch.object(adhd_etl_instance.logger, "warning") as mock_logger_warning:
        extracted_data = adhd_etl_instance.extract()
        assert extracted_data == []
        mock_logger_warning.assert_called_once()
        assert "No PMIDs found or WebEnv/QueryKey missing" in mock_logger_warning.call_args[0][0]
        # Ensure efetch was not called
        efetch_calls = [call for call in mock_get.call_args_list if call[0][0] == EFETCH_URL]
        assert len(efetch_calls) == 0


# Import requests for the HTTPError exception
import requests


# Test for parsing errors during eSearch
@patch("requests.Session.get")
@patch("xml.etree.ElementTree.fromstring")
def test_extract_handles_esearch_xml_parse_error(mock_fromstring, mock_get, adhd_etl_instance):
    """An eSearch body the parser cannot read raises out of extract(): it is not a source without papers."""
    mock_fromstring.side_effect = ET.ParseError("malformed esearch xml")
    mock_esearch_response = MagicMock()
    mock_esearch_response.status_code = 200
    mock_esearch_response.content = b"<malformed_xml>"
    mock_get.return_value = mock_esearch_response

    with patch.object(adhd_etl_instance.logger, "error") as mock_logger_error, pytest.raises(ET.ParseError):
        adhd_etl_instance.extract()
    mock_logger_error.assert_called_once()
    assert "Error parsing eSearch XML response" in mock_logger_error.call_args[0][0]


# Test for parsing errors during eFetch
@patch("requests.Session.get")
@patch("xml.etree.ElementTree.fromstring")
def test_extract_handles_efetch_xml_parse_error(mock_fromstring, mock_get, adhd_etl_instance):
    """An eFetch body the parser cannot read raises out of extract() too, like the same error on eSearch."""
    # This needs two different behaviors for fromstring: success for esearch, failure for efetch
    # And two different behaviors for the session's get: success for esearch, success for efetch (content-wise)

    # First call to fromstring (esearch) should succeed
    esearch_root_mock = ET.Element("eSearchResult")
    ET.SubElement(esearch_root_mock, "WebEnv").text = "FAKE_WEBENV"
    ET.SubElement(esearch_root_mock, "QueryKey").text = "1"
    id_list_mock = ET.SubElement(esearch_root_mock, "IdList")
    ET.SubElement(id_list_mock, "Id").text = "12345"

    # Set up side effects
    # mock_fromstring will be called twice. First for esearch, then for efetch.
    mock_fromstring.side_effect = [
        esearch_root_mock,  # Successful parse for esearch
        ET.ParseError("Malformed eFetch XML"),  # Failed parse for efetch
    ]

    # The session's get will also be called twice.
    mock_esearch_response = MagicMock()
    mock_esearch_response.status_code = 200
    mock_esearch_response.content = SAMPLE_ESEARCH_XML.encode("utf-8")

    mock_efetch_response = MagicMock()
    mock_efetch_response.status_code = 200
    mock_efetch_response.content = b"<malformed_efetch_xml>"  # Content for efetch

    mock_get.side_effect = [mock_esearch_response, mock_efetch_response]

    with patch.object(adhd_etl_instance.logger, "error") as mock_logger_error, pytest.raises(ET.ParseError):
        adhd_etl_instance.extract()
    mock_logger_error.assert_called()
    assert any("Error parsing eFetch XML response" in str(c[0][0]) for c in mock_logger_error.call_args_list)


# --- Tests for transform method ---


@pytest.fixture()
def sample_raw_papers_data():
    return [
        {
            "title": "ADHD Paper One",
            "authors": ["Author A"],
            "url": "https://pubmed.ncbi.nlm.nih.gov/12345/",
            "publication_date": "2023-Jan",
            "abstract": "Abstract one.",
            "doi": "10.1000/1",
        },
        {
            "title": "ADHD Paper Two",
            "authors": ["Author B"],
            "url": "https://pubmed.ncbi.nlm.nih.gov/67890/",
            "publication_date": "2023-Feb",
            "abstract": "Abstract two.",
            "doi": "10.1000/2",
        },
        {
            "title": "ADHD Paper Three",
            "authors": ["Author C"],
            "url": "https://pubmed.ncbi.nlm.nih.gov/11111/",
            "publication_date": "2023-Mar",
            "abstract": "Abstract three.",
            "doi": "10.1000/3",
        },
    ]


def test_transform_maps_data_correctly(adhd_etl_instance, sample_raw_papers_data):
    transformed_papers = adhd_etl_instance.transform(sample_raw_papers_data)

    assert isinstance(transformed_papers, list)
    assert len(transformed_papers) == len(sample_raw_papers_data)

    for i, transformed_paper in enumerate(transformed_papers):
        assert isinstance(transformed_paper, ADHDPublication)
        raw_item = sample_raw_papers_data[i]

        assert transformed_paper.title == raw_item["title"]
        assert transformed_paper.authors == raw_item["authors"]
        assert transformed_paper.publication_date == raw_item.get("publication_date")
        assert transformed_paper.abstract == raw_item.get("abstract")
        assert transformed_paper.doi == raw_item.get("doi")
        assert transformed_paper.url == raw_item["url"]
        assert transformed_paper.source == "PubMed"  # This is set by transform


def test_transform_handles_empty_input(adhd_etl_instance):
    transformed_papers = adhd_etl_instance.transform([])
    assert transformed_papers == []


def test_transform_handles_missing_critical_fields(adhd_etl_instance, caplog):
    # 'title' is a required field in ADHDPublication Pydantic model
    malformed_data = [
        {"title": "Valid Title", "authors": ["Author A"], "url": "https://pubmed.ncbi.nlm.nih.gov/1"},
        {"authors": ["No Title Author"], "url": "https://pubmed.ncbi.nlm.nih.gov/2"},  # missing title
        {"title": "No URL", "authors": ["Author C"]},  # missing url
    ]

    # To capture logs from adhd_etl_instance.logger specifically:
    # Method 1: Patch the logger on the instance if it's already configured
    # with patch.object(adhd_etl_instance.logger, 'error') as mock_logger_error:
    #     transformed_papers = adhd_etl_instance.transform(malformed_data)
    #     assert mock_logger_error.call_count >= 1 # At least one error for the missing title

    # Method 2: Use pytest's caplog fixture (simpler if logger is standard logging)
    # This requires the logger used in the ETL to propagate to root or be captured by pytest.
    # BaseETL's logger is named after the class, so it should be captured by caplog.

    import logging  # Required for caplog to work with named loggers

    caplog.set_level(logging.ERROR, logger="ADHDPublicationETL")  # Ensure we capture errors from this logger

    transformed_papers = adhd_etl_instance.transform(malformed_data)

    # Assertions — the live transform is lenient: it defaults missing titles to
    # "No Title Provided". Item 2 (missing title) gets the default; item 3 has
    # title "No URL" but is missing url (required by the model) so it may be
    # dropped on validation error. Assert at least the valid + defaulted ones.
    titles = [p.title for p in transformed_papers]
    assert "Valid Title" in titles
    assert "No Title Provided" in titles


# --- Tests for load method ---


@pytest.fixture()
def sample_transformed_papers_data():
    return [
        ADHDPublication(
            title="Test Title 1 Loaded",
            authors=["Author X", "Author Y"],
            publication_date="2023 Mar 10",
            abstract="Abstract for loaded paper 1.",
            doi="10.load/test.1",
            url="https://pubmed.ncbi.nlm.nih.gov/load1",
            source="PubMed",
        ),
        ADHDPublication(
            title="Test Title 2 Loaded: Minimal",
            authors=["Author Z"],
            publication_date="2022",
            abstract=None,  # Optional
            doi=None,  # Optional
            url="https://pubmed.ncbi.nlm.nih.gov/load2",
            source="PubMed",
        ),
    ]


def test_load_saves_json_and_csv_correctly(adhd_etl_instance, sample_transformed_papers_data, tmp_path, caplog):
    """load() writes timestamped + latest JSON and CSV files to output_dir."""
    import json as _json

    adhd_etl_instance.output_dir = str(tmp_path)
    caplog.set_level(logging.INFO)

    adhd_etl_instance.load(sample_transformed_papers_data)

    json_dir = tmp_path / "json"
    csv_dir = tmp_path / "csv"

    # JSON: timestamped + latest
    json_files = list(json_dir.glob("*.json"))
    assert (json_dir / "latest_papers.json").exists()
    assert any(p.name.startswith("papers_") and p.name.endswith(".json") for p in json_files)

    # The latest JSON should round-trip to the saved papers
    latest = _json.loads((json_dir / "latest_papers.json").read_text(encoding="utf-8"))
    assert len(latest) == 2
    assert latest[0]["title"] == "Test Title 1 Loaded"

    # CSV: timestamped + latest
    csv_files = list(csv_dir.glob("*.csv"))
    assert (csv_dir / "latest_papers.csv").exists()
    assert any(p.name.startswith("papers_") and p.name.endswith(".csv") for p in csv_files)

    # Log assertions
    assert "Successfully saved" in caplog.text
    assert "latest_papers.json" in caplog.text
    assert "latest_papers.csv" in caplog.text
    assert "Load process completed for 2 papers" in caplog.text


@patch("os.makedirs")
@patch("builtins.open", new_callable=mock_open)
@patch("pandas.DataFrame.to_csv")
def test_load_handles_empty_input(mock_df_to_csv, mock_file_open, mock_os_makedirs, adhd_etl_instance, tmp_path, caplog):
    adhd_etl_instance.output_dir = str(tmp_path)
    caplog.set_level(logging.WARNING)

    adhd_etl_instance.load([])

    mock_os_makedirs.assert_not_called()  # Should not attempt to create dirs if no data
    mock_file_open.assert_not_called()
    mock_df_to_csv.assert_not_called()

    assert "No data provided to load method." in caplog.text


def test_load_creates_output_directories(adhd_etl_instance, sample_transformed_papers_data, tmp_path):
    """load() creates json/ and csv/ subdirectories under output_dir."""
    adhd_etl_instance.output_dir = str(tmp_path)

    adhd_etl_instance.load(sample_transformed_papers_data)

    json_dir = tmp_path / "json"
    csv_dir = tmp_path / "csv"
    assert json_dir.exists(), "JSON directory was not created"
    assert json_dir.is_dir()
    assert csv_dir.exists(), "CSV directory was not created"
    assert csv_dir.is_dir()


# --- Tests for load method: a failed write is not a success (T-359) ---


@pytest.mark.parametrize(
    ("failing", "error"),
    [
        ("builtins.open", OSError("Disk full")),
        ("json.dump", TypeError("Object of type set is not JSON serializable")),
    ],
)
def test_load_raises_when_a_json_file_cannot_be_written(failing, error, adhd_etl_instance, sample_transformed_papers_data, tmp_path):
    """A failed JSON write propagates out of load(), for BaseETL.run() to retry the stage; it used to be logged and swallowed."""
    adhd_etl_instance.output_dir = str(tmp_path)

    with patch(failing, side_effect=error), pytest.raises(type(error), match=str(error)):
        adhd_etl_instance.load(sample_transformed_papers_data)


@pytest.mark.parametrize("error", [OSError("Permission denied"), ValueError("Mismatched columns"), TypeError("Unexpected failure")])
@patch("pandas.DataFrame.to_csv")
def test_load_raises_when_a_csv_file_cannot_be_written(mock_to_csv, error, adhd_etl_instance, sample_transformed_papers_data, tmp_path):
    """A failed to_csv() propagates out of load(): OSError and ValueError through its first clause, anything else through the second."""
    adhd_etl_instance.output_dir = str(tmp_path)
    mock_to_csv.side_effect = error

    with pytest.raises(type(error), match=str(error)):
        adhd_etl_instance.load(sample_transformed_papers_data)

    mock_to_csv.assert_called_once()


# --- Tests for run method ---
#
# Until T-359 the class overrode run() with a pipeline that caught every exception and only logged it: a failing run
# returned normally, and the ETL had no row in the runs aggregate, no retries, no empty-run accounting (T-214) and no
# circuit breaker. The override is gone, so run() is BaseETL.run(), and these tests pin its contract for this ETL.

RAW_PAPER = {"pmid": "1", "title": "Raw Paper", "authors": ["Auth"], "url": "url1", "source": "PubMed"}
TRANSFORMED_PAPER = ADHDPublication(title="Transformed Paper", authors=["Author"], source="PubMed", url="http://example.com/1")


def _latest_summary(etl):
    """The summary of the last run of ``etl``, where BaseETL.run() writes it: ``<output_dir>/run_summary_latest.json``."""
    return json.loads((Path(etl.output_dir) / "run_summary_latest.json").read_text(encoding="utf-8"))


def _runs_row(etl):
    """The row of ``etl`` in the runs aggregate of its isolated root (``data/metrics/etl_runs_latest.json``)."""
    aggregate = Path(etl.data_dir).parent / "metrics" / "etl_runs_latest.json"
    return json.loads(aggregate.read_text(encoding="utf-8"))["runs"][etl.name]


def _assert_recorded_as_failed(etl, message):
    """A run that raised says so where production reads it: in its summary, in its row of the runs aggregate and in the breaker."""
    summary = _latest_summary(etl)
    assert (summary["success"], summary["status"], summary["error_count"]) == (False, "failed", 1)
    assert summary["errors_detail"][0]["message"] == message
    assert _runs_row(etl)["success"] is False
    assert etl.circuit_breaker.state.failure_count == 1


@patch.object(ADHDPublicationETL, "load")
@patch.object(ADHDPublicationETL, "transform")
@patch.object(ADHDPublicationETL, "extract")
def test_run_calls_extract_transform_load_in_order(m_extract, m_transform, m_load, adhd_etl_instance):
    stages = MagicMock()
    stages.attach_mock(m_extract, "extract")
    stages.attach_mock(m_transform, "transform")
    stages.attach_mock(m_load, "load")
    m_extract.return_value = [RAW_PAPER]
    m_transform.return_value = [TRANSFORMED_PAPER]

    metrics = adhd_etl_instance.run()

    assert stages.mock_calls == [call.extract(), call.transform([RAW_PAPER]), call.load([TRANSFORMED_PAPER])]
    assert metrics.is_successful is True

    summary = _latest_summary(adhd_etl_instance)
    assert summary["etl_name"] == adhd_etl_instance.name
    assert (summary["success"], summary["status"]) == (True, "ok")
    assert (summary["records_extracted"], summary["records_transformed"], summary["records_loaded"]) == (1, 1, 1)
    assert _runs_row(adhd_etl_instance)["success"] is True
    assert list(Path(adhd_etl_instance.checkpoint_dir).iterdir()) == []  # the run saved no checkpoint: this ETL writes none


@patch.object(ADHDPublicationETL, "load")
@patch.object(ADHDPublicationETL, "transform")
@patch.object(ADHDPublicationETL, "extract", return_value=[])
def test_run_counts_an_empty_extract_as_an_empty_run(m_extract, m_transform, m_load, adhd_etl_instance):
    metrics = adhd_etl_instance.run()  # returns: the first of three empty runs in a row is not a failure (T-214)

    m_extract.assert_called_once()
    m_transform.assert_not_called()
    m_load.assert_not_called()
    assert metrics.is_successful is False
    summary = _latest_summary(adhd_etl_instance)
    assert (summary["status"], summary["empty_streak"], summary["success"], summary["error_count"]) == ("empty", 1, False, 0)

    adhd_etl_instance.run()
    assert _latest_summary(adhd_etl_instance)["empty_streak"] == 2
    with pytest.raises(ETLError, match="loaded no records for 3 runs in a row"):
        adhd_etl_instance.run()
    m_transform.assert_not_called()
    m_load.assert_not_called()


# A request that failed, or a 200 whose body the parser cannot read: the run fails in this cycle. Until here extract()
# returned [] on all four, and the base class counted the run as an empty one (T-214) for two more cycles.

ESEARCH_OK = SAMPLE_ESEARCH_XML.encode("utf-8")
EFETCH_OK = SAMPLE_EFETCH_XML.encode("utf-8")
MALFORMED = b"<not xml"  # a 200 whose body is not XML: ET.fromstring() raises on it
ESEARCH_XML_WITHOUT_PMIDS = """<?xml version="1.0" encoding="UTF-8" ?>
<eSearchResult>
    <Count>0</Count>
    <RetMax>0</RetMax>
    <RetStart>0</RetStart>
    <QueryKey>1</QueryKey>
    <WebEnv>NCID_1_000000000_000.000.000.000_9001_0000000000_0000000000_0NoMatch_S_MegaStore_F_1</WebEnv>
    <IdList/>
</eSearchResult>
"""
EFETCH_XML_WITHOUT_ARTICLES = """<?xml version="1.0" encoding="UTF-8" ?>
<PubmedArticleSet/>
"""
PREVIOUS_JSON = '[{"title": "The paper of yesterday"}]'
PREVIOUS_CSV = "title,authors\nThe paper of yesterday,Author\n"


def _answered(body: bytes) -> MagicMock:
    """A request that was answered with ``body``."""
    response = MagicMock()
    response.status_code = 200
    response.content = body
    return response


def _parse_error_of(body: bytes) -> str:
    """What ElementTree says of a body that is not XML: the message the run records."""
    with pytest.raises(ET.ParseError) as raised:
        ET.fromstring(body)
    return str(raised.value)


def _never_asked() -> MagicMock:
    raise AssertionError("eFetch was asked although eSearch failed")


def _serve_pubmed(mock_get, answers: dict[str, Callable[[], MagicMock | Exception]]) -> None:
    """Make the session's get() answer each request as told: a response, or the exception the request raises."""

    def get(url: str, **kwargs) -> MagicMock:
        answer = answers[url]()
        if isinstance(answer, Exception):
            raise answer
        return answer

    mock_get.side_effect = get


def _write_the_previous_outputs(etl) -> dict[str, Path]:
    """The files the run before left, as production holds them; returned to be compared byte for byte afterwards."""
    previous = {}
    for kind, name, content in (("json", "latest_papers.json", PREVIOUS_JSON), ("csv", "latest_papers.csv", PREVIOUS_CSV)):
        folder = Path(etl.output_dir) / kind
        folder.mkdir(parents=True, exist_ok=True)
        previous[kind] = folder / name
        previous[kind].write_bytes(content.encode("utf-8"))
    return previous


def _assert_nothing_was_written(previous: dict[str, Path]) -> None:
    """The previous files are byte for byte what they were, and the failed run left no dated copy next to them."""
    for kind, path in previous.items():
        assert path.read_bytes() == (PREVIOUS_JSON if kind == "json" else PREVIOUS_CSV).encode("utf-8")
        assert [dated.name for dated in path.parent.glob("papers_2*")] == []


def _unreachable() -> requests.exceptions.ConnectionError:
    return requests.exceptions.ConnectionError("PubMed unreachable")


@pytest.mark.parametrize(
    ("esearch", "efetch", "gets", "pauses", "message"),
    [
        (lambda: _unreachable(), _never_asked, 3, 2, "ConnectionError"),  # a request error: the run records its class, never its message (T-410)
        (lambda: _answered(ESEARCH_OK), lambda: _unreachable(), 4, 2, "ConnectionError"),
        (lambda: _answered(MALFORMED), _never_asked, 4, 3, f"ParseError: {_parse_error_of(MALFORMED)}"),
        (lambda: _answered(ESEARCH_OK), lambda: _answered(MALFORMED), 8, 3, f"ParseError: {_parse_error_of(MALFORMED)}"),
    ],
    ids=["esearch request", "efetch request", "esearch body", "efetch body"],
)
@patch("time.sleep")
@patch("requests.Session.get")
def test_run_fails_when_pubmed_cannot_be_read(mock_get, mock_sleep, adhd_etl_instance, esearch, efetch, gets, pauses, message):
    """A failed request, or a body the parser cannot read: extract() raises, and through the base that is a failed run.

    It used to return [] there, so the run was counted as an empty one (T-214) and only the third cycle in a row failed.
    """
    _serve_pubmed(mock_get, {ESEARCH_URL: esearch, EFETCH_URL: efetch})
    previous = _write_the_previous_outputs(adhd_etl_instance)

    with pytest.raises(ETLError, match="ETL process 'test_adhd_etl' failed"):
        adhd_etl_instance.run()

    # A request that fails is made three times by the base's fetch and the stage is not started again (T-401: it
    # used to be four attempts of extract, twelve requests). When the error is in the body the stage keeps its four
    # attempts, one request each; and each eFetch follows an eSearch that worked.
    assert mock_get.call_count == gets
    assert mock_sleep.call_count == pauses  # a pause before every retry, patched so nobody waits: two per request that fails, and three per stage that starts again
    _assert_recorded_as_failed(adhd_etl_instance, message)
    _assert_nothing_was_written(previous)


@pytest.mark.parametrize(
    ("esearch_body", "efetch_body", "requests_made"),
    [
        (ESEARCH_XML_WITHOUT_PMIDS.encode("utf-8"), None, 1),  # eSearch answers a history with no PMID: eFetch is not asked
        (ESEARCH_OK, EFETCH_XML_WITHOUT_ARTICLES.encode("utf-8"), 2),  # eFetch answers a set without an article
    ],
    ids=["esearch lists no pmid", "efetch answers no article"],
)
@patch("time.sleep")
@patch("requests.Session.get")
def test_run_counts_a_pubmed_answer_without_papers_as_an_empty_run(mock_get, mock_sleep, adhd_etl_instance, esearch_body, efetch_body, requests_made):
    """The requests succeed and the answers are well-formed, but hold no paper: an empty run (T-214), not a failure."""
    _serve_pubmed(mock_get, {ESEARCH_URL: lambda: _answered(esearch_body), EFETCH_URL: (lambda: _answered(efetch_body)) if efetch_body else _never_asked})

    metrics = adhd_etl_instance.run()  # returns: the first of three empty runs in a row is not a failure (T-214)

    assert metrics.is_successful is False
    assert mock_get.call_count == requests_made  # answered on the first attempt: nothing to retry
    mock_sleep.assert_not_called()
    summary = _latest_summary(adhd_etl_instance)
    assert (summary["status"], summary["empty_streak"], summary["success"], summary["error_count"]) == ("empty", 1, False, 0)
    assert adhd_etl_instance.circuit_breaker.state.failure_count == 0


@patch("time.sleep")
@patch("requests.Session.get")
def test_run_saves_the_papers_pubmed_answers_as_before(mock_get, mock_sleep, adhd_etl_instance):
    _serve_pubmed(mock_get, {ESEARCH_URL: lambda: _answered(ESEARCH_OK), EFETCH_URL: lambda: _answered(EFETCH_OK)})

    metrics = adhd_etl_instance.run()

    assert metrics.is_successful is True
    assert mock_get.call_count == 2 and mock_sleep.call_count == 0
    summary = _latest_summary(adhd_etl_instance)
    assert (summary["status"], summary["records_extracted"], summary["records_transformed"], summary["records_loaded"]) == ("ok", 2, 2, 2)
    saved = json.loads((Path(adhd_etl_instance.output_dir) / "json" / "latest_papers.json").read_text(encoding="utf-8"))
    assert [paper["title"] for paper in saved] == ["A Study on ADHD Interventions.", "Exploring Genetic Markers in ADHD."]
    for kind, name in (("json", "latest_papers.json"), ("csv", "latest_papers.csv")):
        folder = Path(adhd_etl_instance.output_dir) / kind
        assert (folder / name).is_file() and len(list(folder.glob("papers_2*"))) == 1  # the latest file and the dated copy of the run
    assert _runs_row(adhd_etl_instance)["success"] is True


@patch.object(ADHDPublicationETL, "load")
@patch.object(ADHDPublicationETL, "transform", return_value=[])
@patch.object(ADHDPublicationETL, "extract")
def test_run_counts_an_empty_transform_as_an_empty_run(m_extract, m_transform, m_load, adhd_etl_instance):
    m_extract.return_value = [RAW_PAPER]

    adhd_etl_instance.run()

    m_extract.assert_called_once()
    m_transform.assert_called_once_with([RAW_PAPER])
    m_load.assert_not_called()
    summary = _latest_summary(adhd_etl_instance)
    assert (summary["status"], summary["empty_streak"], summary["records_loaded"]) == ("empty", 1, 0)


@patch.object(ADHDPublicationETL, "load")
@patch.object(ADHDPublicationETL, "transform")
@patch.object(ADHDPublicationETL, "extract", side_effect=Exception("Big Extractor Boom"))
def test_run_fails_when_extract_raises(m_extract, m_transform, m_load, adhd_etl_instance):
    adhd_etl_instance.max_retries = 0  # one attempt, so there is no pause before a retry

    with pytest.raises(ETLError, match="Big Extractor Boom"):
        adhd_etl_instance.run()

    m_extract.assert_called_once()
    m_transform.assert_not_called()
    m_load.assert_not_called()
    _assert_recorded_as_failed(adhd_etl_instance, "Exception: Big Extractor Boom")


@patch.object(ADHDPublicationETL, "load")
@patch.object(ADHDPublicationETL, "transform", side_effect=Exception("Transform Failure"))
@patch.object(ADHDPublicationETL, "extract")
def test_run_fails_when_transform_raises(m_extract, m_transform, m_load, adhd_etl_instance):
    adhd_etl_instance.max_retries = 0
    m_extract.return_value = [RAW_PAPER]

    with pytest.raises(ETLError, match="Transform Failure"):
        adhd_etl_instance.run()

    m_extract.assert_called_once()
    m_transform.assert_called_once_with([RAW_PAPER])
    m_load.assert_not_called()
    _assert_recorded_as_failed(adhd_etl_instance, "Exception: Transform Failure")


@patch.object(ADHDPublicationETL, "load", side_effect=Exception("Load Exploded"))
@patch.object(ADHDPublicationETL, "transform")
@patch.object(ADHDPublicationETL, "extract")
def test_run_fails_when_load_raises(m_extract, m_transform, m_load, adhd_etl_instance):
    adhd_etl_instance.max_retries = 0
    m_extract.return_value = [RAW_PAPER]
    m_transform.return_value = [TRANSFORMED_PAPER]

    with pytest.raises(ETLError, match="Load Exploded"):
        adhd_etl_instance.run()

    m_extract.assert_called_once()
    m_transform.assert_called_once_with([RAW_PAPER])
    m_load.assert_called_once_with([TRANSFORMED_PAPER])
    _assert_recorded_as_failed(adhd_etl_instance, "Exception: Load Exploded")


@patch("time.sleep")
@patch.object(ADHDPublicationETL, "load", side_effect=[OSError("Disk full"), None])
@patch.object(ADHDPublicationETL, "transform")
@patch.object(ADHDPublicationETL, "extract")
def test_run_retries_a_failing_stage_and_succeeds_when_the_retry_works(m_extract, m_transform, m_load, mock_sleep, adhd_etl_instance):
    """One retry: the stage runs twice, with the production pause between the attempts (patched, so nobody waits)."""
    adhd_etl_instance.max_retries = 1
    m_extract.return_value = [RAW_PAPER]
    m_transform.return_value = [TRANSFORMED_PAPER]

    assert adhd_etl_instance.run().is_successful is True

    assert m_load.call_count == 2
    mock_sleep.assert_called_once_with(5)
    assert _latest_summary(adhd_etl_instance)["success"] is True


@patch("time.sleep")
@patch.object(ADHDPublicationETL, "load", side_effect=OSError("Disk full"))
@patch.object(ADHDPublicationETL, "transform")
@patch.object(ADHDPublicationETL, "extract")
def test_run_fails_when_the_stage_keeps_failing_after_its_retries(m_extract, m_transform, m_load, mock_sleep, adhd_etl_instance):
    adhd_etl_instance.max_retries = 1
    m_extract.return_value = [RAW_PAPER]
    m_transform.return_value = [TRANSFORMED_PAPER]

    with pytest.raises(ETLError, match="Disk full"):
        adhd_etl_instance.run()

    assert m_load.call_count == 2  # the attempt and its one retry
    mock_sleep.assert_called_once_with(5)
    _assert_recorded_as_failed(adhd_etl_instance, "OSError: Disk full")


@patch.object(ADHDPublicationETL, "transform")
@patch.object(ADHDPublicationETL, "extract")
def test_run_fails_when_a_write_fails(m_extract, m_transform, adhd_etl_instance):
    """The defect one level down: load() logged a failed write and returned, and the run passed as a success."""
    adhd_etl_instance.max_retries = 0
    m_extract.return_value = [RAW_PAPER]
    m_transform.return_value = [TRANSFORMED_PAPER]

    # The ``write_json_whole`` of this module is the one that fails, for its file of papers. The base class writes the summary of the
    # run through its own import of the helper, and that summary must still be written for the assertions below.
    with patch("src.etl.adhd.adhd_publications_etl.write_json_whole", side_effect=OSError("Disk full")), pytest.raises(ETLError, match="Disk full"):
        adhd_etl_instance.run()

    _assert_recorded_as_failed(adhd_etl_instance, "OSError: Disk full")


# --- What is said of a request that failed (T-410, points 3 and 5; T-455) ---
#
# The message of a failed request repeats the address that was asked for, and any key in it. Whether the run fails does not
# change. Until T-455 the two handlers of a failed request wrote a line of their own first, saying what error_text says; they
# are gone: the error goes out of extract() as the request raised it, and the stage says the failure in the one ERROR line of
# the run, with the class of the error and its status.

KEYED_ESEARCH = "https://example.invalid/esearch.fcgi?key=NOT-A-REAL-KEY"  # a made-up address and key: no service is asked
KEYED_EFETCH = "https://example.invalid/efetch.fcgi?key=NOT-A-REAL-KEY"


def _no_answer(address: str) -> Callable[[], Exception]:
    """A request to ``address`` that gets no answer: its error says the address."""
    return lambda: s.http_error(address, kind=requests.exceptions.ConnectionError)


def _refused(address: str) -> Callable[[], Exception]:
    """A request to ``address`` that is answered with a 503: its error says the address."""
    return lambda: s.http_error(address, status=503)


def _says_neither_address(text: str) -> None:
    """``text`` names neither the made-up address of the test nor the key in it."""
    assert "example.invalid" not in text and "NOT-A-REAL-KEY" not in text


@pytest.mark.parametrize(
    ("failing", "answer", "gets", "type_", "said"),
    [
        ("esearch", _no_answer, 3, "ConnectionError", "ConnectionError"),
        ("esearch", _refused, 3, "HTTPError", "HTTPError 503"),
        ("efetch", _no_answer, 4, "ConnectionError", "ConnectionError"),  # the eSearch that worked, then three attempts
        ("efetch", _refused, 4, "HTTPError", "HTTPError 503"),
    ],
    ids=["esearch, no answer", "esearch, 503", "efetch, no answer", "efetch, 503"],
)
@patch("time.sleep")
@patch("requests.Session.get")
def test_a_failed_request_is_said_by_its_class_and_its_status_in_the_log_and_in_the_record_never_by_its_address(mock_get, mock_sleep, adhd_etl_instance, failing, answer, gets, type_, said, caplog):
    """A failed request is said in the log and in the summary of the run as error_text says it, and the run fails as before.

    It used to be said with the message of the request, which repeats the address and any key in it. No answer or an error
    status, the base asks three times before the request gives up (T-401). And until T-455 the module said it first in a line
    of its own, before the stage: one ERROR line per failed run now, the stage's.
    """
    _serve_pubmed(
        mock_get,
        {
            ESEARCH_URL: answer(KEYED_ESEARCH) if failing == "esearch" else lambda: _answered(ESEARCH_OK),
            EFETCH_URL: answer(KEYED_EFETCH) if failing == "efetch" else _never_asked,
        },
    )
    previous = _write_the_previous_outputs(adhd_etl_instance)
    adhd_etl_instance.max_retries = 0  # one attempt of the stage: the request is the level that retries (T-401)

    with caplog.at_level(logging.DEBUG, logger=adhd_etl_instance.logger.name), pytest.raises(ETLError, match="ETL process 'test_adhd_etl' failed"):
        adhd_etl_instance.run()

    assert mock_get.call_count == gets
    assert mock_sleep.call_count == 2  # a pause before each new attempt (patched, so nobody waits)
    assert s.loud(caplog, adhd_etl_instance.logger.name) == [  # one ERROR line per failed run, the stage's: T-423 made the stage say it where it failed, T-455 took the module's line away
        s.Said("ERROR", f"extract failed, its request gave up: {said}", False),  # the base class, once the request has given up
    ]
    # The line of the stage names the stage alone. Which request failed is said by the INFO line that announced it, the last one
    # of the ETL's logger before the failure: eSearch or eFetch
    announced = [record for record in caplog.records if record.name == adhd_etl_instance.logger.name and record.levelname == "INFO"][-1].getMessage()
    assert announced.startswith("Searching PubMed with terms") if failing == "esearch" else announced.endswith("Fetching the history set...")
    # The line of ``handle_exception`` and the timer's say the failure again at DEBUG: the same class, never the address
    quiet = [record for record in caplog.records if record.name == adhd_etl_instance.logger.name and record.getMessage().startswith(("Exception occurred", "Operation "))]
    assert [(record.levelname, record.getMessage()) for record in quiet[:1]] == [("DEBUG", f"Exception occurred in test_adhd_etl: {said}")]
    assert len(quiet) == 2 and quiet[1].levelname == "DEBUG" and quiet[1].getMessage().startswith("Operation ETL_test_adhd_etl failed in ")
    for record in quiet:
        assert record.exc_info is None
        _says_neither_address(record.getMessage())
    summary = _latest_summary(adhd_etl_instance)
    assert (summary["success"], summary["status"], summary["error_count"]) == (False, "failed", 1)
    assert [(detail["type"], detail["message"]) for detail in summary["errors_detail"]] == [(type_, said)]
    _says_neither_address(json.dumps(summary))
    aggregate = Path(adhd_etl_instance.data_dir).parent / "metrics" / "etl_runs_latest.json"
    assert _runs_row(adhd_etl_instance)["success"] is False
    _says_neither_address(aggregate.read_text(encoding="utf-8"))
    assert adhd_etl_instance.circuit_breaker.state.failure_count == 1
    _assert_nothing_was_written(previous)
