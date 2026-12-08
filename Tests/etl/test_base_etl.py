import io
import json
import logging
import os
import re
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, call, patch

import pytest
import requests
import urllib3
from tenacity import RetryCallState

import src.etl.base as etl_base
from src.config.settings import get_settings
from src.data_quality.deduplication import DeduplicationEngine
from src.etl.base import BaseETL, ETLCheckpoint, ETLError
from src.etl.base import DataFrameETL as ActualDataFrameETL
from src.etl.base import SimpleETL as ActualSimpleETL
from src.exceptions.etl import CheckpointError
from src.models.base import BaseModel, TimestampedModel
from src.utils.datetime_utils import utc_now


# Basic Test Model
class SimpleTestModel(BaseModel):
    data: str


# Concrete ETL Implementation for Testing (inherits from generic BaseETL)
# ``retry_delay`` is 0: a stage that fails on purpose is still retried three times, which is what the tests
# count, but with the 5 s of production eleven of them waited 35 to 70 s each for the pauses (T-235).
class SimpleTestETL(BaseETL[dict, SimpleTestModel]):
    def __init__(self, name="test_etl", description=None, batch_size=None, enable_checkpointing=True, max_retries=3, retry_delay=0):
        super().__init__(name=name, description=description, batch_size=batch_size, enable_checkpointing=enable_checkpointing, max_retries=max_retries, retry_delay=retry_delay)

        self.extract_called = False
        self.transform_called = False
        self.load_called = False
        self.transform_error_item = None
        self.load_error = False
        # Default 2-record payload so extract() yields records (tests expect 2).
        # Individual tests may override this (e.g. set to [] for empty-extract cases).
        self.extract_data_payload = [{"id": 1, "data": "first"}, {"id": 2, "data": "second"}]

    def extract(self) -> list[dict]:
        self.extract_called = True
        self.logger.info("Extracting data...")
        if self.name == "extract_error_etl":
            raise ETLError("Simulated extraction error")
        return self.extract_data_payload

    def transform(self, extracted_data: list[dict]) -> list[SimpleTestModel]:
        self.transform_called = True
        transformed_list = []
        for item in extracted_data:
            if self.transform_error_item and item["id"] == self.transform_error_item:
                raise ETLError(f"Simulated transform error for item {item['id']}")
            transformed_list.append(SimpleTestModel(data=item["data"]))
        return transformed_list

    def load(self, transformed_data: list[SimpleTestModel]) -> None:
        self.load_called = True
        if self.load_error:
            raise ETLError("Simulated load error")
        for item in transformed_data:
            self.logger.debug(f"Loaded item: {item.data}")


@pytest.fixture(autouse=True)
def _isolated_data_root(tmp_path, monkeypatch):
    """Isolate every BaseETL filesystem write into pytest's tmp_path.

    BaseETL resolves ALL of its paths from the cached settings singleton
    (``get_settings().project_root``): ``data_dir`` / ``checkpoint_dir`` /
    ``output_dir``, the circuit-breaker state file
    (``data/<name>/circuit_breaker.json``), checkpoint files, the run-summary
    writer (``data/<name>/output/run_summary_*.json``) and the aggregated
    metrics writer (``data/metrics/...``). Patching ``project_root`` on that
    singleton reroutes every one of those writes — and this module's own path
    assertions — into tmp_path instead of the real ``data/`` directory.

    Also clears persisted circuit-breaker state inside the isolated root before
    each test: without this, a prior run's failures trip the breaker and later
    success tests get skipped ('circuit breaker is OPEN').
    """
    monkeypatch.setattr(get_settings(), "project_root", str(tmp_path))

    data_root = Path(tmp_path) / "data"
    for cb_file in data_root.glob("*/circuit_breaker.json"):
        cb_file.unlink(missing_ok=True)
    yield


@pytest.fixture()
def simple_etl():
    etl = SimpleTestETL(name="test_etl")
    # Reset in-process breaker state as well (loaded at __init__ time).
    from src.etl.circuit_breaker import CircuitBreakerState

    etl.circuit_breaker.state = CircuitBreakerState(etl_name="test_etl")
    return etl


def test_etl_initialization(simple_etl):
    assert simple_etl.name == "test_etl"
    assert simple_etl.logger is not None
    assert simple_etl.logger.name == "ETL.test_etl"
    metrics = simple_etl.metrics
    assert metrics.records_extracted == 0
    assert metrics.error_count == 0
    settings = get_settings()
    expected_data_dir = Path(settings.project_root) / "data" / "test_etl"
    assert simple_etl.data_dir == expected_data_dir
    assert simple_etl.checkpoint_dir == expected_data_dir / "checkpoints"
    assert simple_etl.output_dir == expected_data_dir / "output"


def test_etl_run_success(simple_etl):
    metrics_result = simple_etl.run()
    assert metrics_result.is_successful is True
    assert simple_etl.extract_called is True
    assert simple_etl.transform_called is True
    assert simple_etl.load_called is True
    assert metrics_result.records_extracted == 2
    assert metrics_result.records_transformed == 2
    assert metrics_result.records_loaded == 2
    assert metrics_result.duration_seconds > 0
    assert metrics_result.error_count == 0


def test_etl_run_extract_error():
    etl = SimpleTestETL(name="extract_error_etl")
    with pytest.raises(ETLError, match="ETL process 'extract_error_etl' failed: ETLError: Simulated extraction error"):
        etl.run()
    assert etl.extract_called is True
    assert etl.transform_called is False
    assert etl.load_called is False
    metrics = etl.metrics
    assert metrics.records_extracted == 0
    assert metrics.error_count > 0  # error_count should be incremented by _retry_operation


def test_etl_run_transform_error():
    etl = SimpleTestETL(name="transform_error_etl")
    etl.transform_error_item = 1
    with pytest.raises(ETLError, match="ETL process 'transform_error_etl' failed: ETLError: Simulated transform error for item 1"):
        etl.run()
    assert etl.extract_called is True
    assert etl.transform_called is True
    assert etl.load_called is False
    metrics = etl.metrics
    assert metrics.records_extracted == 2
    assert metrics.records_transformed == 0
    assert metrics.error_count > 0


def test_etl_run_load_error():
    etl = SimpleTestETL(name="load_error_etl")
    etl.load_error = True
    with pytest.raises(ETLError, match="ETL process 'load_error_etl' failed: ETLError: Simulated load error"):
        etl.run()
    assert etl.extract_called is True
    assert etl.transform_called is True
    assert etl.load_called is True
    metrics = etl.metrics
    assert metrics.records_extracted == 2
    assert metrics.records_transformed == 2
    assert metrics.records_loaded == 0
    assert metrics.error_count > 0


@patch("src.etl.base.get_logger")
def test_etl_custom_logger_name(mock_get_logger):
    mock_logger = MagicMock()
    mock_get_logger.return_value = mock_logger
    etl = SimpleTestETL(name="custom_logger_name_test")
    mock_get_logger.assert_called_with(f"ETL.{etl.name}")


def test_base_etl_abstract_methods_instantiation():
    # Python 3.12+ changed the message wording; match the class + method names robustly.
    with pytest.raises(TypeError, match=r"BaseETL.*extract.*load.*transform"):
        BaseETL(name="abstract_test_direct_instantiation")

    class IncompleteETL(BaseETL[dict, SimpleTestModel]):
        def extract(self):
            return []

        def transform(self, data):
            return []

        # load is missing

    with pytest.raises(TypeError, match=r"IncompleteETL.*load"):
        IncompleteETL(name="incomplete_etl")


def test_base_etl_abstract_methods_not_implemented():
    class PartiallyImplementedETL(BaseETL[dict, dict]):
        pass

    with pytest.raises(TypeError, match=r"PartiallyImplementedETL.*extract.*load.*transform"):
        PartiallyImplementedETL(name="partially_implemented_etl")

    # Removed flawed test for ConcreteButCallsSuperOnAbstract


@patch("time.sleep", side_effect=InterruptedError("Simulated interruption during sleep"))
def test_etl_run_interrupted(mock_sleep, simple_etl):
    def interrupting_extract():
        time.sleep(1)
        return []

    simple_etl.extract = interrupting_extract

    with pytest.raises(ETLError, match="ETL process 'test_etl' failed: InterruptedError: Simulated interruption during sleep"):
        simple_etl.run()

    metrics = simple_etl.metrics
    assert metrics.error_count > 0


def test_etl_log_summary_on_success(simple_etl, caplog):
    simple_etl.run()
    log_output = caplog.text
    assert f"ETL process completed successfully. Success rate: {simple_etl.metrics.success_rate:.1f}%" in log_output
    assert f"Extracted {simple_etl.metrics.records_extracted} records" in log_output
    assert "Operation ETL_test_etl completed in" in log_output


def test_etl_log_summary_on_failure(caplog):
    """T-410: ``handle_exception`` names the stage and the class of the error, and a local error keeps its message. The extra fields of its line hold what is safe only.

    Since T-423 the line goes out at DEBUG: the stage that failed said it at ERROR, where it happened.
    """
    etl_fail = SimpleTestETL(name="fail_summary_etl")
    etl_fail.load_error = True
    with caplog.at_level(logging.DEBUG):  # DEBUG too, where the line goes out since T-423
        with pytest.raises(ETLError):  # error is expected
            etl_fail.run()
    # The wrapped "ETL process '...' failed" form lives only on the raised ETLError, not in caplog.
    lines = [record for record in caplog.records if record.getMessage().startswith("Exception occurred")]
    assert [(record.levelname, record.getMessage()) for record in lines] == [("DEBUG", "Exception occurred in fail_summary_etl: ETLError: Simulated load error")]
    assert lines[0].extra_fields == {"error_code": "WT_ETL_ERROR", "exception_type": "ETLError", "etl_name": "fail_summary_etl"}


def test_a_failed_run_still_writes_its_row_in_the_metrics(tmp_path):
    """Until the 2026-12-01 the aggregate was written without ``default=str``: the datetime of the run's verdict broke the dump on every
    failed run ("Object of type datetime is not JSON serializable"), so Metrics kept the previous success and the per-ETL file was never reached."""
    etl_fail = SimpleTestETL(name="fail_metrics_etl")
    etl_fail.load_error = True
    with pytest.raises(ETLError):
        etl_fail.run()

    metrics_dir = Path(tmp_path) / "data" / "metrics"
    row = json.loads((metrics_dir / "etl_runs_latest.json").read_text(encoding="utf-8"))["runs"]["fail_metrics_etl"]
    assert row["success"] is False and row["error_count"] >= 1
    latest = json.loads((metrics_dir / "fail_metrics_etl" / "latest_metrics.json").read_text(encoding="utf-8"))
    assert latest["is_successful"] is False


def test_actual_simpleetl_save_as_json():
    """SimpleETL.load() writes a timestamped JSON file to its output dir."""
    import json as _json

    data_to_save = [{"key": "value1"}, {"key": "value2"}]
    settings = get_settings()

    actual_simple_etl = ActualSimpleETL(name="json_save_test")
    actual_simple_etl.extract = MagicMock(return_value=data_to_save)
    output_dir_for_actual_etl = Path(settings.project_root) / "data" / actual_simple_etl.name / "output"

    actual_simple_etl.run()

    # Live SimpleETL.load() goes through write_json_whole (a temporary file, then a rename), so verify the
    # actual file on disk rather than mocking builtins.open / json.dump.
    json_files = list(output_dir_for_actual_etl.glob("json_save_test_*.json"))
    assert json_files, "Expected a timestamped JSON output file"
    out_path = json_files[0]
    assert out_path.name.startswith("json_save_test_")
    assert out_path.name.endswith(".json")
    # The written content should round-trip to the saved data.
    loaded = _json.loads(out_path.read_text(encoding="utf-8"))
    assert loaded == data_to_save


@patch("pandas.DataFrame.to_csv")
def test_actual_dataframeetl_save_as_csv(mock_to_csv):
    try:
        import pandas as pd
    except ImportError:
        pytest.skip("pandas not installed")

    data_to_save = [{"col1": 1, "col2": "a"}, {"col1": 2, "col2": "b"}]

    class TestDFETL(ActualDataFrameETL[dict, SimpleTestModel]):
        # Provide concrete implementations for all abstract methods
        def extract_to_dataframe(self) -> pd.DataFrame:
            return pd.DataFrame(self.extract_data_payload)  # Use a consistent data source

        def transform_dataframe(self, df: pd.DataFrame) -> list[SimpleTestModel]:
            return [SimpleTestModel(data=row["col2"]) for _, row in df.iterrows()]

        # BaseETL abstract methods also need implementation if not using DataFrameETL's defaults
        def extract(self) -> list[dict]:  # Override if BaseETL default is not desired
            return self.extract_data_payload

        def load(self, data: list[SimpleTestModel]):
            filename = f"{self.name}_test_output.csv"
            list_of_dicts = [item.model_dump() for item in data]
            self.save_as_csv(list_of_dicts, filename)

        # Add a dummy attribute used by SimpleTestETL for consistency if needed by test setup
        extract_data_payload = data_to_save

    etl_df = TestDFETL(name="csv_save_test")

    etl_df.run()

    mock_to_csv.assert_called_once()
    call_args = mock_to_csv.call_args[0]
    saved_path = Path(call_args[0])
    assert saved_path.parent == etl_df.output_dir
    assert saved_path.name == f"{etl_df.name}_test_output.csv"
    assert mock_to_csv.call_args[1]["index"] is False
    assert mock_to_csv.call_args[1]["encoding"] == "utf-8"


def test_dataframe_etl_init_pandas():
    try:
        import pandas as pd

        class TestDF(ActualDataFrameETL[dict, SimpleTestModel]):
            def extract_to_dataframe(self):
                return pd.DataFrame()

            def transform_dataframe(self, df: pd.DataFrame) -> list[SimpleTestModel]:
                return []

            def extract(self):
                return []

            def transform(self, data):
                return []  # Add type hint if InputType is not Any

            def load(self, data):
                pass

        etl = TestDF(name="test_df_init")
        assert hasattr(etl, "pd")
        assert etl.pd == pd
    except ImportError:
        pytest.skip("pandas not installed")


@patch("pathlib.Path.mkdir")
def test_ensure_directories_called_on_init(mock_mkdir):
    # Instantiation triggers _ensure_directories -> mkdir for 3 dirs.
    SimpleTestETL(name="ensure_dir_test")

    # _ensure_directories creates 3 dirs (data_dir, checkpoint_dir, output_dir),
    # each via mkdir(parents=True, exist_ok=True). Other components may also
    # call mkdir during init, so assert the 3 expected calls are present.
    calls = [call(parents=True, exist_ok=True), call(parents=True, exist_ok=True), call(parents=True, exist_ok=True)]
    mock_mkdir.assert_has_calls(calls, any_order=True)
    assert mock_mkdir.call_count >= 3


@patch("src.etl.base.write_json_whole", side_effect=OSError("Disk full"))
@patch("src.etl.base.get_logger")
def test_simpleetl_load_json_io_error(mock_get_logger, mock_write_json):
    mock_etl_logger = MagicMock()
    mock_get_logger.return_value = mock_etl_logger

    etl_instance = ActualSimpleETL(name="json_io_error_etl", retry_delay=0)  # the load fails on purpose: no pause between its retries
    # Provide data so load() is reached and tries to write.
    etl_instance.extract = MagicMock(return_value=[{"key": "value"}])

    with pytest.raises(ETLError) as exc_info:
        etl_instance.run()

    assert "ETL process 'json_io_error_etl' failed: OSError: Disk full" in str(exc_info.value)
    logged_error = any("Disk full" in str(c[0][0]) for c in mock_etl_logger.error.call_args_list)
    assert logged_error, "Original 'Disk full' error not logged at ERROR by the stage that failed."


@patch("pandas.DataFrame.to_csv", side_effect=OSError("Permission denied"))
@patch("src.etl.base.get_logger")
def test_dataframeetl_save_as_csv_io_error(mock_get_logger, mock_to_csv):
    try:
        import pandas as pd

        class TestDFETL(ActualDataFrameETL[dict, SimpleTestModel]):
            def extract_to_dataframe(self) -> pd.DataFrame:
                return pd.DataFrame([{"col1": 1}])

            def transform_dataframe(self, df: pd.DataFrame) -> list[SimpleTestModel]:
                return [SimpleTestModel(data=str(row["col1"])) for _, row in df.iterrows()]

            def extract(self):
                return self.extract_to_dataframe().to_dict(orient="records")

            def transform(self, data):
                return self.transform_dataframe(pd.DataFrame(data))

            def load(self, data: list[SimpleTestModel]):
                pass

        mock_etl_logger_df = MagicMock()
        mock_get_logger.return_value = mock_etl_logger_df

        etl_instance = TestDFETL(name="csv_io_error_etl")
        data_to_save_list_of_dicts = [{"col1": 1}]

        with pytest.raises(IOError, match="Permission denied"):
            etl_instance.save_as_csv(data_to_save_list_of_dicts, "test.csv")

    except ImportError:
        pytest.skip("pandas not installed")


class WatchtowerErrorETL(SimpleTestETL):
    def extract(self) -> list[dict]:
        from src.exceptions.base import WatchtowerError

        raise WatchtowerError("Simulated WatchtowerError during extract")


def test_etl_run_with_watchtower_error():
    etl = WatchtowerErrorETL(name="wt_error_etl")
    with pytest.raises(ETLError, match="ETL process 'wt_error_etl' failed: WatchtowerError: Simulated WatchtowerError during extract"):
        etl.run()
    metrics = etl.metrics
    assert metrics.error_count > 0


class GenericErrorETL(SimpleTestETL):
    def transform(self, extracted_data: list[dict]) -> list[SimpleTestModel]:
        raise ValueError("A generic value error in transform")


def test_etl_run_with_generic_error():
    etl = GenericErrorETL(name="generic_error_etl")
    with pytest.raises(ETLError, match="ETL process 'generic_error_etl' failed: ValueError: A generic value error in transform"):
        etl.run()
    metrics = etl.metrics
    assert metrics.error_count > 0


@patch("src.etl.base.get_logger")
def test_log_final_status_on_failure_logs_error_details(mock_get_logger, caplog):
    mock_etl_logger = MagicMock()
    mock_get_logger.return_value = mock_etl_logger

    etl = SimpleTestETL(name="log_final_status_test_fail")
    etl.load_error = True

    with pytest.raises(ETLError):
        etl.run()

    # Second run fails the same way (load_error still True).
    with pytest.raises(ETLError, match="Simulated load error"):
        etl.run()

    metrics = etl.metrics
    assert metrics.records_extracted == 2
    assert metrics.records_transformed == 2
    assert metrics.records_loaded == 0
    assert metrics.error_count > 0


def test_metrics_on_full_transform_then_load_fail():
    etl = SimpleTestETL("full_transform_load_fail_etl")
    etl.load_error = True
    with pytest.raises(ETLError, match="Simulated load error"):
        etl.run()
    metrics = etl.metrics
    assert metrics.records_extracted == 2
    assert metrics.records_transformed == 2
    assert metrics.records_loaded == 0
    assert metrics.error_count > 0


def test_etl_logger_namespacing():
    etl_instance = SimpleTestETL(name="specific_etl_name")
    assert etl_instance.logger.name == "ETL.specific_etl_name"


class EmptyExtractETL(SimpleTestETL):
    def extract(self) -> list[dict]:
        self.extract_called = True
        self.logger.info("Extracting data... found none.")
        return []


def test_etl_run_with_empty_extraction():
    etl = EmptyExtractETL(name="empty_extract_etl")
    metrics_result = etl.run()
    assert etl.extract_called is True
    assert etl.transform_called is False
    assert etl.load_called is False
    metrics = etl.metrics
    assert metrics.records_extracted == 0
    assert metrics.records_transformed == 0
    assert metrics.records_loaded == 0
    assert metrics.error_count == 0
    assert metrics_result.is_successful is False  # is_successful requires records_loaded > 0


class FilterAllTransformETL(SimpleTestETL):
    def transform(self, extracted_data: list[dict]) -> list[SimpleTestModel]:
        self.transform_called = True
        return []


def test_etl_run_with_empty_transform_output():
    etl = FilterAllTransformETL(name="filter_all_transform_etl")
    metrics_result = etl.run()
    assert etl.extract_called is True
    assert etl.transform_called is True
    assert etl.load_called is False
    metrics = etl.metrics
    assert metrics.records_extracted == 2
    assert metrics.records_transformed == 0
    assert metrics.records_loaded == 0
    assert metrics.error_count == 0
    assert metrics_result.is_successful is False


def test_base_etl_metrics_repr():
    from datetime import datetime

    from src.etl.base import ETLMetrics as ActualETLMetrics

    start_time = datetime(2023, 1, 1, 12, 0, 0)
    metrics = ActualETLMetrics(start_time=start_time)
    metrics.records_extracted = 10
    metrics.records_transformed = 5
    metrics.records_loaded = 5
    metrics.end_time = datetime(2023, 1, 1, 12, 1, 0)
    metrics.duration_seconds = 60.0

    repr_str = repr(metrics)
    assert "start_time=datetime.datetime(2023, 1, 1, 12, 0)" in repr_str
    assert "records_extracted=10" in repr_str
    assert "duration_seconds=60.0" in repr_str


def test_base_etl_default_repr(simple_etl):
    repr_str = repr(simple_etl)
    assert simple_etl.__class__.__name__ in repr_str
    # hex(id()) case (lowercase) may differ from the repr's 0x... case; compare lower.
    assert hex(id(simple_etl)).lstrip("0x") in repr_str.lower()


@patch("pathlib.Path.mkdir")
def test_ensure_data_path_permission_error(mock_mkdir):
    with patch("pathlib.Path.mkdir", side_effect=PermissionError("Cannot create dir for test")) as mock_failing_mkdir:
        with pytest.raises(PermissionError, match="Cannot create dir for test") as exc_info:
            SimpleTestETL(name="ensure_dir_perm_error_etl")
        mock_failing_mkdir.assert_called()
        assert isinstance(exc_info.value, PermissionError)


def test_etl_run_when_not_pending_base_behavior(simple_etl):
    pass


# Test _retry_operation directly for more granular control
def test_retry_operation_success_on_first_try(simple_etl):
    mock_op = MagicMock(return_value="success")
    result = simple_etl._retry_operation("test_op", mock_op)
    assert result == "success"
    mock_op.assert_called_once()


def test_retry_operation_success_after_retries(simple_etl):
    mock_op = MagicMock(side_effect=[ETLError("fail1"), ETLError("fail2"), "success"])
    result = simple_etl._retry_operation("test_op_retry", mock_op)
    assert result == "success"
    assert mock_op.call_count == 3
    # NOTE: _retry_operation does not increment metrics.error_count itself;
    # only run()'s except block does (via add_error_detail). So error_count stays 0 here.


def test_retry_operation_all_retries_fail(simple_etl):
    mock_op = MagicMock(side_effect=ETLError("persistent failure"))
    simple_etl.max_retries = 2  # Limit retries for this test
    with pytest.raises(ETLError, match="persistent failure"):
        simple_etl._retry_operation("test_op_fail", mock_op)
    assert mock_op.call_count == 3  # 1 initial + 2 retries


# Test checkpointing logic
@patch("src.etl.base.BaseETL._save_checkpoint")
@patch("src.etl.base.BaseETL._load_checkpoint")
def test_checkpointing_load_and_save(mock_load_checkpoint, mock_save_checkpoint, simple_etl):
    # Simulate no existing checkpoint
    mock_load_checkpoint.return_value = None

    # Simulate data processing that would trigger checkpoint save
    # For this test, we'll directly call _save_checkpoint after a mock "processing" step
    # In a real scenario, a stage that walks its records by slices would call _save_checkpoint.

    # Initial run part (extract)
    simple_etl.extract()

    # Simulate a checkpoint being created/updated during processing
    # (e.g., inside such a walk over slices, which we are not fully running here)
    # We need to manually create a checkpoint object to save
    if simple_etl.enable_checkpointing:
        # Create a dummy current_checkpoint as if processing started
        simple_etl.current_checkpoint = ETLCheckpoint(etl_name=simple_etl.name, checkpoint_id="test_checkpoint_1", timestamp=datetime.utcnow(), processed_count=1, last_processed_id="item1")
        simple_etl._save_checkpoint(simple_etl.current_checkpoint)
        mock_save_checkpoint.assert_called_with(simple_etl.current_checkpoint)

    # Simulate a subsequent run that loads the checkpoint
    mock_load_checkpoint.return_value = simple_etl.current_checkpoint
    # (or a new one based on what was saved)

    # This part is more conceptual for testing load, as run() calls _load_checkpoint internally.
    # We've already asserted save. To test load, we'd typically check if
    # self.current_checkpoint is populated after BaseETL.__init__ or at start of run().
    # Let's verify that if _load_checkpoint is called (e.g. in a new ETL instance init or run), it's used.

    # To directly test _load_checkpoint behavior:
    # new_etl_instance = SimpleTestETL(name="test_etl_load_checkpoint") # uses the mocked _load_checkpoint
    # assert new_etl_instance.current_checkpoint is not None # if mock_load_checkpoint returned something
    # This would require the mock_load_checkpoint to be active when new_etl_instance is created.
    # The current patch scope is only for this test function.

    # For simplicity, we've tested that _save_checkpoint is called.
    # Testing _load_checkpoint's effect on resuming an ETL is more complex and
    # would involve mocking extract/transform to behave differently based on checkpoint.


def test_a_checkpoint_the_base_saves_is_said_at_debug_and_nothing_of_it_reaches_the_common_log(tmp_path, caplog):
    """T-449: the base wrote an INFO line for each checkpoint it saved, and an ETL that checkpoints every page wrote 56 of them
    in a run (Gumroad) and 10 in another (Viajeros). The line is at DEBUG now: at INFO, the level of the common log, a save
    says nothing. The text of the line is as it was."""
    etl = SimpleTestETL(name="checkpoint_levels", retry_delay=0)
    checkpoint = ETLCheckpoint(etl_name=etl.name, checkpoint_id="page_1", timestamp=utc_now(), processed_count=1)
    path = etl.checkpoint_dir / "latest.json"

    with caplog.at_level(logging.INFO, logger=etl.logger.name):  # the level of the common log
        etl._save_checkpoint(checkpoint)
    assert [(record.levelname, record.getMessage()) for record in caplog.records] == []

    with caplog.at_level(logging.DEBUG, logger=etl.logger.name):
        etl._save_checkpoint(checkpoint)
    assert [(record.levelname, record.getMessage()) for record in caplog.records] == [
        ("DEBUG", f"Saving checkpoint to {path}"),
        ("DEBUG", f"Checkpoint page_1 saved successfully to {path}"),
    ]




def test_a_failed_enrichment_says_the_type_of_the_error_never_its_message(simple_etl, caplog, monkeypatch):
    """Enrichment asks a model, and its failure is a warning the run goes on from: the type of the error, never the message
    a request error repeats (T-410). The enricher is replaced: no model is asked."""
    import src.intelligence.enrichment as enrichment

    address = "https://example.invalid/enrich?key=NOT-A-REAL-KEY"  # made up, and so is its key
    enricher = MagicMock()
    enricher.enrich_batch.side_effect = requests.ConnectionError(f"connection refused for url: {address}")
    monkeypatch.setattr(enrichment, "ContentEnricher", lambda: enricher)
    simple_etl.enable_enrichment = True
    caplog.set_level(logging.WARNING, logger=simple_etl.logger.name)

    simple_etl.run()

    assert [record.getMessage() for record in caplog.records if record.getMessage().startswith("AI Enrichment failed")] == ["AI Enrichment failed: ConnectionError"]
    assert "example.invalid" not in caplog.text and "NOT-A-REAL-KEY" not in caplog.text
    assert simple_etl.load_called  # the records are loaded without what the model would have added


# Test should_stop_on_error
def test_should_stop_on_error(simple_etl):
    assert simple_etl.should_stop_on_error(KeyboardInterrupt()) is True
    assert simple_etl.should_stop_on_error(MemoryError()) is True
    assert simple_etl.should_stop_on_error(SystemExit()) is True
    assert simple_etl.should_stop_on_error(ValueError("test")) is False
    assert simple_etl.should_stop_on_error(ETLError("test etl error")) is False


# Test _generate_checksum
def test_generate_checksum(simple_etl):
    data1 = {"key1": "value1", "key2": 123}
    data2 = {"key2": 123, "key1": "value1"}  # Same data, different order
    data3 = {"key1": "value1", "key2": "123"}  # Different data type

    checksum1 = simple_etl._generate_checksum(data1)
    checksum2 = simple_etl._generate_checksum(data2)
    checksum3 = simple_etl._generate_checksum(data3)

    assert checksum1 == checksum2  # Checksum should be order-independent for dicts
    assert checksum1 != checksum3  # Different data should have different checksums
    assert len(checksum1) == 64  # SHA256 hex digest length


# Test behavior of run() when extract returns data but transform returns empty list
def test_run_extract_has_data_transform_empty(simple_etl):
    simple_etl.transform = MagicMock(return_value=[])  # Transform filters everything

    metrics = simple_etl.run()
    assert metrics.records_extracted == 2
    assert metrics.records_transformed == 0
    assert metrics.records_loaded == 0
    assert metrics.is_successful is False  # Because records_loaded is 0
    assert simple_etl.load_called is False  # Load should not be called if transform is empty as per updated run()


# Test behavior of run() when extract returns no data
def test_run_extract_no_data(simple_etl):
    simple_etl.extract_data_payload = []
    metrics = simple_etl.run()
    assert metrics.records_extracted == 0
    assert metrics.records_transformed == 0
    assert metrics.records_loaded == 0
    # BaseETL.run() logs "No data extracted." and ends without error: a first empty run does not
    # fail (T-214). is_successful requires records_loaded > 0, so it stays False here.
    assert metrics.is_successful is False
    assert simple_etl.transform_called is False
    assert simple_etl.load_called is False
    assert metrics.error_count == 0


# Test DataFrameETL abstract method instantiation
def test_dataframe_etl_abstract_instantiation():
    class IncompleteDFETL(ActualDataFrameETL):
        # Missing extract_to_dataframe and transform_dataframe
        def extract(self):
            return []  # BaseETL abstract

        def transform(self, data):
            return []

        def load(self, data):
            pass

    with pytest.raises(TypeError, match=r"IncompleteDFETL.*extract_to_dataframe.*transform_dataframe"):
        IncompleteDFETL(name="incomplete_df_etl")


# Test DataFrameETL's default extract/transform/load if pandas is not available after __init__
# This tests the case where pandas was available at __init__ but somehow removed before run.
# More of an edge case, but good for robustness.
@patch("importlib.import_module")  # To allow DataFrameETL to instantiate
def test_dataframe_etl_run_methods_if_pandas_becomes_unavailable(mock_import_module_std):
    try:
        import pandas as pd

        # Ensure pandas is initially available for __init__
        sys.modules["pandas"] = pd
    except ImportError:
        pytest.skip("pandas not installed")

    class ConcreteDFETL(ActualDataFrameETL[list[dict], SimpleTestModel]):
        extract_data_payload = [{"id": 1, "value": "test_df"}]

        def extract_to_dataframe(self) -> pd.DataFrame:
            if not hasattr(self, "pd"):
                raise ImportError("Pandas gone in extract_to_dataframe")
            return self.pd.DataFrame(self.extract_data_payload)

        def transform_dataframe(self, df: pd.DataFrame) -> list[SimpleTestModel]:
            if not hasattr(self, "pd"):
                raise ImportError("Pandas gone in transform_dataframe")
            return [SimpleTestModel(data=str(row["value"])) for _, row in df.iterrows()]

        # load is inherited and will try to use self.pd

    etl = ConcreteDFETL(name="df_pandas_disappears_etl")

    # Now, simulate pandas becoming unavailable *after* instantiation
    original_pandas = sys.modules.get("pandas")
    if "pandas" in sys.modules:
        del sys.modules["pandas"]
    if hasattr(etl, "pd"):  # also remove from instance if it was set
        del etl.pd

    # The test's own methods raise ImportError when pandas is gone.
    with pytest.raises(ImportError, match="Pandas gone in extract_to_dataframe"):
        etl.extract_to_dataframe()

    # Reset for transform test
    if "pandas" in sys.modules:
        del sys.modules["pandas"]  # Ensure it's gone
    if hasattr(etl, "pd"):
        del etl.pd
    with pytest.raises(ImportError, match="Pandas gone in transform_dataframe"):
        etl.transform_dataframe(MagicMock())

    # Reset for load test
    if "pandas" in sys.modules:
        del sys.modules["pandas"]
    if hasattr(etl, "pd"):
        del etl.pd
    # Inherited load([]) with empty data returns early ("No data to load"),
    # so it does NOT raise — verify it completes without error.
    etl.load([])

    # Restore pandas
    if original_pandas:
        sys.modules["pandas"] = original_pandas
    elif "pandas" in sys.modules:  # If it got re-added by some magic, ensure it's gone if it wasn't there
        del sys.modules["pandas"]


# Test DataFrameETL's default load method's behavior
@patch("pandas.DataFrame.to_csv")
def test_dataframeetl_default_load(mock_df_to_csv):
    try:
        import pandas as pd
    except ImportError:
        pytest.skip("Pandas not installed.")

    class TestLoadDFETL(ActualDataFrameETL[dict, SimpleTestModel]):
        # Concrete implementation of abstract methods
        def extract_to_dataframe(self) -> pd.DataFrame:
            return pd.DataFrame([{"data": "test1"}, {"data": "test2"}])

        def transform_dataframe(self, df: pd.DataFrame) -> list[SimpleTestModel]:
            return [SimpleTestModel(data=row["data"]) for idx, row in df.iterrows()]

        # extract and transform will use the above via default implementations in ActualDataFrameETL
        # load will use the default implementation in ActualDataFrameETL

    etl = TestLoadDFETL(name="df_default_load_test")
    # Manually set extract_data_payload for the default extract() to pick up if it were used,
    # but we are testing the DataFrame path.
    # The default .extract() in DataFrameETL calls .extract_to_dataframe()
    # The default .transform() in DataFrameETL calls .transform_dataframe()

    etl.run()  # This should call the default load

    mock_df_to_csv.assert_called_once()
    call_args = mock_df_to_csv.call_args
    # Check filename argument passed to to_csv
    expected_filename = etl.output_dir / f"{etl.name}_output.csv"
    assert Path(call_args[0][0]) == expected_filename
    # Check other arguments
    assert call_args[1]["index"] is False


# --- T-214: runs without records ---


def _latest_summary(etl: SimpleTestETL) -> dict:
    return json.loads((etl.output_dir / "run_summary_latest.json").read_text(encoding="utf-8"))


def test_three_empty_runs_in_a_row_fail_the_third():
    """T-214: a run without records used to exit 0, so a source stayed silent for months; the third in a row fails."""
    etl = SimpleTestETL(name="quiet_etl")
    etl.run()
    with_records = _latest_summary(etl)
    assert (with_records["status"], with_records["empty_streak"]) == ("ok", 0)

    etl.extract_data_payload = []
    for streak in (1, 2):
        etl.run()
        summary = _latest_summary(etl)
        assert (summary["status"], summary["empty_streak"], summary["success"]) == ("empty", streak, False)
        assert summary["error_count"] == 0  # the first two are still a completed run

    with patch.object(etl.circuit_breaker, "record_failure") as record_failure, pytest.raises(ETLError, match="loaded no records for 3 runs in a row"):
        etl.run()
    record_failure.assert_not_called()  # a quiet source is not a failing dependency: the breaker keeps out of it

    summary = _latest_summary(etl)
    assert (summary["status"], summary["empty_streak"], summary["success"]) == ("empty", 3, False)
    assert summary["last_records_at"] == with_records["end_time"]
    assert summary["errors_detail"][-1]["type"] == "EmptyStreak"
    assert etl.circuit_breaker.state.is_open is False


def test_a_source_that_never_loaded_records_is_counted_the_same_way():
    """T-214: every ETL of a cycle is expected to bring records; one that never did is a defect no one has seen."""
    etl = EmptyExtractETL(name="new_etl")

    etl.run()
    etl.run()
    with pytest.raises(ETLError, match="3 runs in a row; it has never loaded records"):
        etl.run()

    assert _latest_summary(etl)["last_records_at"] is None


def test_a_run_with_records_starts_the_streak_over():
    """T-214: the streak counts consecutive empty runs."""
    etl = SimpleTestETL(name="now_and_then_etl")
    full = etl.extract_data_payload

    for payload, expected in ((full, 0), ([], 1), (full, 0), ([], 1), ([], 2), (full, 0)):
        etl.extract_data_payload = payload
        etl.run()
        assert _latest_summary(etl)["empty_streak"] == expected


def test_a_summary_from_before_the_streak_existed_still_seeds_it(caplog):
    """T-214: the summaries production already holds carry no streak; the last run with records is read from its end time."""
    etl = SimpleTestETL(name="deployed_etl")
    etl.output_dir.joinpath("run_summary_latest.json").write_text(json.dumps({"etl_name": "deployed_etl", "records_loaded": 12, "end_time": "2026-11-30T09:46:00", "success": True}), encoding="utf-8")

    etl.extract_data_payload = []
    etl.run()

    summary = _latest_summary(etl)
    assert (summary["status"], summary["empty_streak"], summary["last_records_at"]) == ("empty", 1, "2026-11-30T09:46:00")
    assert "loaded no records (1 of 3 runs in a row before it fails)" in caplog.text


def test_a_run_that_raises_starts_the_streak_over():
    """T-214: a failed run is a failure of its own; the streak counts empty runs, not runs without records of any kind."""
    etl = SimpleTestETL(name="flaky_etl", max_retries=0, retry_delay=0)
    etl.extract_data_payload = []
    etl.run()
    assert _latest_summary(etl)["empty_streak"] == 1

    extract = etl.extract
    etl.extract = MagicMock(side_effect=ETLError("source down"))
    with pytest.raises(ETLError):
        etl.run()
    assert (_latest_summary(etl)["status"], _latest_summary(etl)["empty_streak"]) == ("failed", 0)

    etl.extract = extract
    etl.run()
    assert _latest_summary(etl)["empty_streak"] == 1


def test_without_proxies_the_etl_keeps_one_http_session_and_a_run_closes_it(monkeypatch):
    """T-353: every access built a new session and none was ever closed; without proxies they would all be the same one."""
    etl = SimpleTestETL(name="session_etl", retry_delay=0)
    monkeypatch.setattr(etl.proxy_manager, "proxies", [])  # what production has: no proxy reaches the container
    built = []
    get_session = etl.proxy_manager.get_session
    monkeypatch.setattr(etl.proxy_manager, "get_session", lambda retries: built.append(get_session(retries=retries)) or built[-1])

    first = etl.http_session
    assert etl.http_session is first and len(built) == 1  # one session for the whole instance, not one per request

    close = MagicMock()
    monkeypatch.setattr(first, "close", close)
    etl.run()

    close.assert_called_once()
    second = etl.http_session
    assert second is not first and len(built) == 2  # a closed session is never handed out again


def test_a_run_that_fails_closes_the_http_session_too(monkeypatch):
    """T-353: the session goes in the ``finally`` of ``run``, success or not."""
    etl = SimpleTestETL(name="flaky_session_etl", max_retries=0, retry_delay=0)
    monkeypatch.setattr(etl.proxy_manager, "proxies", [])
    close = MagicMock()
    monkeypatch.setattr(etl.http_session, "close", close)
    etl.extract = MagicMock(side_effect=ETLError("source down"))

    with pytest.raises(ETLError):
        etl.run()

    close.assert_called_once()


def test_with_proxies_every_access_still_gets_a_new_session(monkeypatch):
    """T-353: the rotation stays. With proxies configured each request leaves through the next one, so none is kept."""
    etl = SimpleTestETL(name="rotating_etl", retry_delay=0)
    proxies = ["http://proxy1.invalid:8080", "http://proxy2.invalid:8080"]
    monkeypatch.setattr(etl.proxy_manager, "proxies", proxies)

    first, second = etl.http_session, etl.http_session

    assert first is not second
    assert (first.proxies["http"], second.proxies["http"]) == (proxies[0], proxies[1])
    assert etl._http_session is None


def test_closing_when_no_session_was_kept_is_nothing():
    """T-353: the circuit breaker skips a run before any request; ``close_http_session`` must still be safe to call."""
    SimpleTestETL(name="unfetched_etl", retry_delay=0).close_http_session()


class AskingThroughTheTransportETL(SimpleTestETL):
    """An ETL whose extract asks through ``http_session``, the session whose transport asks again on its own."""

    def __init__(self):
        super().__init__(name="transport_etl", retry_delay=0)

    def extract(self) -> list[dict]:
        self.http_session.get(ADDRESS, timeout=5)
        return self.extract_data_payload


def test_a_run_whose_transport_gave_up_says_it_once_at_error_and_never_through_urllib3(monkeypatch, caplog):
    """The transport of ``http_session`` asks again three times on its own, and each retry made urllib3 log the address, key
    included, into the common log (T-423). The ETL keeps one line at ERROR, the one of its stage: the class of the error."""
    etl = AskingThroughTheTransportETL()
    _no_proxies(etl, monkeypatch)
    new_conn = _source_that_never_answers(monkeypatch)

    with caplog.at_level(logging.INFO):
        with pytest.raises(ETLError, match="ETL process 'transport_etl' failed: ConnectionError"):
            etl.run()

    assert new_conn.call_count == 16  # four connections per attempt of the stage, four attempts of the stage
    said = [(record.levelname, record.getMessage()) for record in caplog.records if record.name == etl.logger.name]
    assert [message for level, message in said if level == "ERROR"] == ["extract failed after 4 attempts: ConnectionError"]
    assert [record.getMessage() for record in caplog.records if record.name.startswith("urllib3")] == []
    _nothing_of_the_message(caplog.text, *(str(record.__dict__) for record in caplog.records))


ANSWER = b"HTTP/1.1 200 OK\r\nX-Broken\r\nContent-Length: 0\r\n\r\n"  # made up: a header without a colon, which http.client reads with a defect


def _a_connection_that_answers(monkeypatch, answer: bytes) -> list[logging.LogRecord]:
    """The pool builds a connection whose socket answers ``answer``, a made-up socket: above it everything is the real code of
    urllib3 and of ``http.client``, which parses the bytes, and no request leaves (the same double as in ``test_proxy_manager.py``).

    Returns the records ``urllib3.connection`` hands over, before any filter reads them: the line the library writes for these headers.
    """

    class Socket:
        def sendall(self, data: bytes) -> None:
            pass

        def makefile(self, *args, **kwargs) -> io.BytesIO:
            return io.BytesIO(answer)

        def settimeout(self, *args: object) -> None:
            pass

        def close(self) -> None:
            pass

    def new_conn(pool):
        connection = pool.ConnectionCls(host=pool.host, port=pool.port, timeout=pool.timeout.connect_timeout)
        connection.sock = Socket()
        connection.is_verified = True  # the socket was never wrapped in TLS: without this the pool would warn
        return connection

    monkeypatch.setattr(urllib3.connectionpool.HTTPSConnectionPool, "_new_conn", new_conn)

    made: list[logging.LogRecord] = []
    handle = logging.Logger.handle

    def spying(logger: logging.Logger, record: logging.LogRecord) -> None:
        if logger.name == "urllib3.connection":
            made.append(record)
        handle(logger, record)

    monkeypatch.setattr(logging.Logger, "handle", spying)
    return made


def test_a_run_whose_answer_carries_a_defective_header_reads_it_and_says_no_address_through_urllib3(monkeypatch, caplog):
    """The other line of urllib3 with the address in it (T-433): at WARNING, under ``urllib3.connection``, «Failed to parse
    headers (url=…)» with a traceback, when ``http.client`` reads a defect in the headers of the answer. The run reads the
    answer, a 200, and the log holds neither the address nor the key."""
    etl = AskingThroughTheTransportETL()
    _no_proxies(etl, monkeypatch)
    made = _a_connection_that_answers(monkeypatch, ANSWER)

    with caplog.at_level(logging.INFO):  # as the common log: nothing below INFO
        assert etl.run().is_successful

    assert len(made) == 1 and made[0].levelname == "WARNING"  # the premise: the library writes one line for these headers, and the filter saw it
    assert HOST in made[0].getMessage() and KEY in made[0].getMessage()
    assert [record.getMessage() for record in caplog.records if record.name.startswith("urllib3")] == []
    _nothing_of_the_message(caplog.text, *(str(record.__dict__) for record in caplog.records))


class FetchingETL(SimpleTestETL):
    """An ETL whose extract asks one address through the base's ``fetch_url`` (T-401)."""

    def __init__(self, **kwargs):
        super().__init__(name="fetching_etl", retry_delay=0, **kwargs)
        self.stages = 0

    def extract(self) -> list[dict]:
        self.stages += 1
        self.fetch_url("https://source.invalid/feed")
        return self.extract_data_payload


def _no_proxies(etl, monkeypatch) -> None:
    """What production has: no proxy reaches the container, so the sessions are kept."""
    monkeypatch.setattr(etl.proxy_manager, "proxies", [])


def _source_that_never_answers(monkeypatch) -> MagicMock:
    """Refuse every connection to the source below ``requests``, where the transport decides whether to ask again.

    ``_new_conn`` is the one call that opens the socket, so counting it counts the connections, whichever level
    asked for them. Nothing waits: the pauses of the transport, of ``fetch_url`` and of the stage are all ``time.sleep``.
    """
    new_conn = MagicMock(side_effect=urllib3.exceptions.NewConnectionError(None, "connection refused"))
    monkeypatch.setattr(urllib3.connection.HTTPSConnection, "_new_conn", new_conn)
    monkeypatch.setattr(time, "sleep", MagicMock())
    return new_conn


def test_fetch_url_asks_a_source_that_never_answers_three_times(monkeypatch):
    """T-401: three attempts by ``fetch_url``, and no fourth connection for each of them by the transport underneath.

    In production on 2026-12-05 a site that did not answer cost twelve connections per address here.
    """
    etl = FetchingETL()
    _no_proxies(etl, monkeypatch)
    new_conn = _source_that_never_answers(monkeypatch)

    with pytest.raises(requests.exceptions.ConnectionError):
        etl.fetch_url("https://source.invalid/feed")

    assert new_conn.call_count == 3
    assert time.sleep.call_count == 2  # two seconds each: before the second attempt and before the third


def test_fetch_url_waits_two_seconds_before_each_of_its_two_new_attempts():
    """The docstring of ``fetch_url`` promised «two and four seconds» apart (T-423).

    The waits are read from the wait strategy of its own decorator, as tenacity reads one before each new attempt:
    two seconds and two seconds. ``multiplier=1`` with ``min=2``: the wait doubles with the attempt, and is never
    under two. A strategy changed without the docstring fails here, and so does a docstring changed without it.
    """
    retrying = BaseETL._request.retry
    state = RetryCallState(retry_object=retrying, fn=None, args=(), kwargs={})
    waits = []
    for _ in range(2):  # before the second attempt and before the third
        waits.append(retrying.wait(state))
        state.prepare_for_next_attempt()

    assert waits == [2.0, 2.0]
    assert "two seconds and two seconds" in BaseETL.fetch_url.__doc__


ADDRESS = "https://example.invalid/feed?key=NOT-A-REAL-KEY"  # made up, the key included: no request leaves this file
HOST = "example.invalid"
KEY = "NOT-A-REAL-KEY"


def _answered(status: int) -> requests.Response:
    """What ``requests`` answers with ``status``: ``raise_for_status`` raises for it an ``HTTPError`` that repeats the address."""
    response = requests.Response()
    response.status_code = status
    response.reason = "Service Unavailable" if status >= 400 else "OK"
    response.url = ADDRESS
    return response


def _refusal() -> requests.exceptions.ConnectionError:
    """What ``requests`` raises when nobody answers: the message repeats the address asked for, the key of its query string included."""
    return requests.exceptions.ConnectionError(f"HTTPSConnectionPool(host='{HOST}', port=443): Max retries exceeded with url: /feed?key={KEY} (Caused by NewConnectionError('refused'))")


def test_the_notice_of_a_retry_of_a_request_names_the_etl_and_never_the_address(monkeypatch, caplog):
    """T-410: the notice printed the address asked for, and an address can carry a key. It names the ETL, the attempt, the seconds and the class of the error."""
    with pytest.raises(requests.HTTPError) as raised:
        _answered(503).raise_for_status()
    assert ADDRESS in str(raised.value)  # the premise: the message of the error repeats the address, the key included

    etl = FetchingETL()
    _no_proxies(etl, monkeypatch)
    monkeypatch.setattr(time, "sleep", MagicMock())
    get = MagicMock(side_effect=[_answered(503), _answered(503), _answered(200)])
    monkeypatch.setattr(requests.Session, "get", get)

    with caplog.at_level(logging.WARNING, logger=etl_base._retry_logger.name):
        etl.fetch_url(ADDRESS)

    assert get.call_count == 3
    assert [slept.args[0] for slept in time.sleep.call_args_list] == [2.0, 2.0]  # what the policy waits: the line says the same
    notices = [record.getMessage() for record in caplog.records if record.levelno == logging.WARNING]
    assert notices == ["Retrying the request of fetching_etl (attempt 1/3), waiting 2.0s: HTTPError 503", "Retrying the request of fetching_etl (attempt 2/3), waiting 2.0s: HTTPError 503"]
    assert "example.invalid" not in caplog.text and "NOT-A-REAL-KEY" not in caplog.text, caplog.text


def test_a_stage_whose_request_gave_up_is_not_started_again(monkeypatch, caplog):
    """T-401: a request that used its three attempts fails the stage at once; the base class does not run it three more times.

    Every request of the new attempt would fail the same way. With the three levels, ``opensource_projects_etl``
    spent the 1,800 s of the orchestrator's limit on a site that was down, and was killed instead of failing.
    """
    etl = FetchingETL()
    _no_proxies(etl, monkeypatch)
    new_conn = _source_that_never_answers(monkeypatch)

    with pytest.raises(ETLError, match="ETL process 'fetching_etl' failed"):
        etl.run()

    assert (etl.stages, new_conn.call_count) == (1, 3)
    assert "extract failed, its request gave up" in caplog.text


def test_a_stage_that_fails_for_another_reason_is_still_tried_again(monkeypatch):
    """T-401 changes only a stage left by a request: any other failure keeps the three retries of the base class."""
    etl = FetchingETL()
    _no_proxies(etl, monkeypatch)
    etl.extract = MagicMock(side_effect=ETLError("the parser lost the feed"))

    with pytest.raises(ETLError):
        etl.run()

    assert etl.extract.call_count == 4


def test_fetch_url_gives_ten_seconds_to_connect_and_thirty_to_read(monkeypatch):
    """T-401: a connection nobody establishes in ten seconds will not be; a slow body keeps its thirty seconds."""
    etl = FetchingETL()
    _no_proxies(etl, monkeypatch)
    get = MagicMock(return_value=MagicMock())
    monkeypatch.setattr(requests.Session, "get", get)

    etl.fetch_url("https://source.invalid/slow-body")
    etl.fetch_url("https://source.invalid/explicit", timeout=5)

    assert [called.kwargs["timeout"] for called in get.call_args_list] == [(10, 30), 5]


def test_a_run_closes_the_session_fetch_url_asks_through_too(monkeypatch):
    """The session without transport retries is kept like ``http_session`` (T-353) and closed the same way."""
    etl = FetchingETL()
    _no_proxies(etl, monkeypatch)
    monkeypatch.setattr(requests.Session, "get", MagicMock(return_value=MagicMock()))
    first = etl._request_session

    assert etl._request_session is first and first is not etl.http_session
    close = MagicMock()
    monkeypatch.setattr(first, "close", close)
    etl.run()

    close.assert_called_once()
    assert etl._request_session is not first


def test_the_last_line_of_a_stage_asked_once_says_one_attempt(monkeypatch, caplog):
    """A class that asks its stage once (``max_retries=0``, as the feed ETLs do since T-397) does not fail «after 1 attempts»."""
    etl = FetchingETL(max_retries=0)
    _no_proxies(etl, monkeypatch)
    etl.extract = MagicMock(side_effect=ETLError("the parser lost the feed"))

    with pytest.raises(ETLError):
        etl.run()

    assert etl.extract.call_count == 1
    assert "extract failed after 1 attempt: ETLError: the parser lost the feed" in caplog.text


# --- what a failed run says of the error (T-410) ---
#
# The message of a request error repeats the address that was asked for, with its query string, and an address can carry a
# key. The log, the run summary, the metrics files and the traceback of the error raised all said it. Each says now what
# ``error_text`` says: the class of the error with its HTTP status, and its message when the error is a local one.


def _nothing_of_the_message(*texts: str) -> None:
    """``texts`` hold neither the address, nor the key, nor the message of the request error."""
    for text in texts:
        assert HOST not in text and KEY not in text and "Max retries exceeded" not in text, text[:600]


def _last_frame_line(frames: str) -> str:
    """The ``File`` line of the frame where the error was raised, the last of a traceback."""
    return [line for line in frames.splitlines() if line.startswith('  File "')][-1]


class RefusedAtExtractETL(SimpleTestETL):
    """An ETL whose extract is refused every time, as ``requests`` reports it when nobody answers."""

    def __init__(self, **kwargs):
        super().__init__(name="refused_at_extract_etl", retry_delay=0, **kwargs)
        self.stages = 0

    def extract(self) -> list[dict]:
        self.stages += 1
        raise _refusal()


def test_a_run_whose_stage_raises_a_request_error_says_its_class_and_its_frames_and_never_its_message(tmp_path, caplog):
    """T-410: in the log, in every file of the run under the isolated root, and in the traceback of the error raised."""
    etl = RefusedAtExtractETL()
    assert HOST in str(_refusal()) and KEY in str(_refusal())  # the premise

    with caplog.at_level(logging.DEBUG):
        with pytest.raises(ETLError) as raised:
            etl.run()

    assert etl.stages == 4  # the rule changes what is said of a failure, never whether the run fails
    _nothing_of_the_message(caplog.text, *(str(record.__dict__) for record in caplog.records))
    assert "extract failed after 4 attempts: ConnectionError" in caplog.text
    assert "Exception occurred in refused_at_extract_etl: ConnectionError" in caplog.text

    # The error raised keeps the frames of the failure, names neither the error beneath nor its message, and keeps its ``cause``.
    assert str(raised.value) == "ETL process 'refused_at_extract_etl' failed: ConnectionError"
    assert raised.value.__cause__ is None and raised.value.__suppress_context__
    assert isinstance(raised.value.cause, requests.exceptions.ConnectionError)
    printed = "".join(traceback.format_exception(raised.value))
    assert _last_frame_line(printed).endswith(" in extract")
    assert printed.rstrip("\n").endswith("src.exceptions.etl.ETLError: ETL process 'refused_at_extract_etl' failed: ConnectionError")
    _nothing_of_the_message(printed)

    # Every file of the run: the summary (dated and latest), the metrics of the ETL (dated and latest) and the runs aggregate.
    files = sorted(path for path in (Path(tmp_path) / "data").rglob("*") if path.is_file())
    written = [path for path in files if path.name.startswith("run_summary") or path.name.endswith("_metrics.json") or path.name == "etl_runs_latest.json"]
    assert len(written) == 5, [path.name for path in files]
    for path in files:
        _nothing_of_the_message(path.read_text(encoding="utf-8"))
    for path in written:
        content = json.loads(path.read_text(encoding="utf-8"))
        details = content["runs"][etl.name]["errors_detail"] if path.name == "etl_runs_latest.json" else content["errors_detail"]  # the aggregate keeps the row of the run
        assert [(detail["type"], detail["message"]) for detail in details] == [("ConnectionError", "ConnectionError")], path.name
        assert _last_frame_line(details[0]["stack_trace"]).endswith(" in extract"), path.name


def test_a_local_error_keeps_its_message_in_the_summary_and_its_traceback():
    etl = SimpleTestETL(name="extract_error_etl")
    with pytest.raises(ETLError):
        etl.run()

    detail = etl.metrics.errors_detail[0]
    assert (detail["type"], detail["message"]) == ("ETLError", "ETLError: Simulated extraction error")
    assert detail["stack_trace"].rstrip("\n").endswith("src.exceptions.etl.ETLError: ETLError: Simulated extraction error")
    assert _last_frame_line(detail["stack_trace"]).endswith(" in extract")


class UnansweredStageETL(SimpleTestETL):
    """An ETL whose stage is answered a 503 every time: the error carries the status, and its message repeats the address."""

    def __init__(self, **kwargs):
        super().__init__(name="unanswered_stage_etl", retry_delay=0, **kwargs)

    def extract(self) -> list[dict]:
        _answered(503).raise_for_status()
        return self.extract_data_payload


def test_the_lines_of_a_stage_the_class_asks_again_say_the_class_and_the_status_and_never_the_address(monkeypatch, caplog):
    """The three lines of ``_retry_operation``: the attempt that failed, and the last one when the stage is given up."""
    monkeypatch.setattr(time, "sleep", MagicMock())
    with pytest.raises(ETLError):
        UnansweredStageETL().run()

    said = [(record.levelname, record.getMessage()) for record in caplog.records if record.getMessage().startswith("extract failed")]
    assert said == [("WARNING", "extract failed (attempt 1/4): HTTPError 503. Retrying in 0s..."), ("WARNING", "extract failed (attempt 2/4): HTTPError 503. Retrying in 0s..."), ("WARNING", "extract failed (attempt 3/4): HTTPError 503. Retrying in 0s..."), ("ERROR", "extract failed after 4 attempts: HTTPError 503")]
    _nothing_of_the_message(caplog.text, *(str(record.__dict__) for record in caplog.records))


def test_the_line_of_a_stage_whose_request_gave_up_says_the_class_and_never_the_address(monkeypatch, caplog):
    """The request used its three attempts (T-401): the stage is not started again, and the line that says so quoted the error."""
    etl = FetchingETL()
    _no_proxies(etl, monkeypatch)
    monkeypatch.setattr(time, "sleep", MagicMock())
    get = MagicMock(side_effect=_refusal())
    monkeypatch.setattr(requests.Session, "get", get)

    with caplog.at_level(logging.WARNING):
        with pytest.raises(ETLError):
            etl.run()

    assert get.call_count == 3 and etl.stages == 1
    assert [record.getMessage() for record in caplog.records if record.getMessage().startswith("extract failed")] == ["extract failed, its request gave up: ConnectionError"]
    _nothing_of_the_message(caplog.text, *(str(record.__dict__) for record in caplog.records))


def test_a_deduplication_that_fails_on_a_request_error_says_its_class_in_its_line_and_in_its_detail_and_never_its_message(caplog):
    """The engine is a library too: what it raises may repeat an address. The run goes on with the records it had."""

    class Stamped(TimestampedModel):
        title: str
        data: str

    etl = SimpleTestETL(name="dedup_refused_etl", retry_delay=0)
    etl.enable_deduplication = True
    etl.deduplication_engine = DeduplicationEngine()
    etl.deduplication_engine.find_duplicates = MagicMock(side_effect=_refusal())
    etl.transform = MagicMock(return_value=[Stamped(title="first", data="first"), Stamped(title="second", data="second")])

    with caplog.at_level(logging.WARNING):
        etl.run()

    assert [record.getMessage() for record in caplog.records if record.getMessage().startswith("Deduplication failed")] == ["Deduplication failed: ConnectionError"]
    assert etl.metrics.errors_detail[0]["message"] == "Deduplication failed: ConnectionError"
    assert etl.metrics.records_loaded == 2
    _nothing_of_the_message(caplog.text, *(str(record.__dict__) for record in caplog.records))


def test_the_warning_of_a_summary_that_cannot_be_written_says_the_class_of_the_error_and_never_its_message(monkeypatch, caplog):
    """Said, never raised: the run ends as it would have."""
    refused = PermissionError(13, "Permission denied", ADDRESS)  # an OS error names the file it could not touch
    assert HOST in str(refused) and KEY in str(refused)
    monkeypatch.setattr("src.etl.base.write_json_whole", MagicMock(side_effect=refused))

    with caplog.at_level(logging.WARNING):
        metrics = SimpleTestETL(name="unwritable_summary_etl", retry_delay=0).run()

    assert metrics.is_successful
    assert [record.getMessage() for record in caplog.records if record.getMessage().startswith("Failed to write ETL run summary")] == ["Failed to write ETL run summary: PermissionError"]
    _nothing_of_the_message(caplog.text, *(str(record.__dict__) for record in caplog.records))


# --- what a checkpoint or a purge that failed says (the form of T-410) ---
#
# A reader meets these lines after a failure. They printed the exception as it came (``{e}``): an OS error gave its text
# without its class, a JSON error gave «Expecting value: …» alone and a validation error of Pydantic a paragraph; and the
# checkpoint lines printed the whole path of a file that is always the same one, under the ETL's own folder. Each says now
# what ``error_text`` says of the error, its class first, and the checkpoint file by its name.
#
# The purge says each file it skips, by its name under the output folder. A failure of the purge itself goes up to the run,
# which says the step once and goes on. Until then the purge swallowed it in a line of its own, without the class of the
# error, and the line of the run, «Retention step failed», was never written.


def _refusing(monkeypatch, method: str, refused: Path, error: Exception) -> None:
    """``Path.<method>`` refuses ``refused`` with ``error``; every other path goes through."""
    original = getattr(Path, method)

    def refusing(self: Path, *args, **kwargs):
        if self == refused:
            raise error
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, method, refusing)


NOT_A_CHECKPOINT = "{}"  # a JSON file that is no checkpoint: three fields are missing


def _said_by_the_etl(caplog, etl: SimpleTestETL) -> list[str]:
    """The messages of the records of the ETL's logger among all the test captured."""
    return [record.getMessage() for record in caplog.records if record.name == etl.logger.name]


def test_a_checkpoint_that_cannot_be_read_is_said_with_the_class_of_the_error_and_the_file_by_its_name(monkeypatch, caplog):
    """«I/O error loading checkpoint <the whole path>: [Errno 13] Permission denied» before: no class, and a path that the name
    of the logger and of the file already say."""
    etl = SimpleTestETL(name="checkpoint_unreadable", retry_delay=0)
    (etl.checkpoint_dir / "latest.json").write_text(NOT_A_CHECKPOINT, encoding="utf-8")
    _refusing(monkeypatch, "read_text", etl.checkpoint_dir / "latest.json", PermissionError(13, "Permission denied"))

    with caplog.at_level(logging.WARNING), pytest.raises(CheckpointError):  # it raises as it always did
        etl._load_checkpoint()

    assert _said_by_the_etl(caplog, etl) == ["I/O error loading checkpoint latest.json: PermissionError: [Errno 13] Permission denied"]


def test_a_checkpoint_that_is_not_json_is_said_with_the_class_of_the_error_and_the_file_by_its_name(caplog):
    """«JSON decode error loading checkpoint <the whole path>: Expecting property name…» before: no class said what failed."""
    etl = SimpleTestETL(name="checkpoint_not_json", retry_delay=0)
    (etl.checkpoint_dir / "latest.json").write_text("{ not json", encoding="utf-8")

    with caplog.at_level(logging.WARNING), pytest.raises(CheckpointError):
        etl._load_checkpoint()

    said = _said_by_the_etl(caplog, etl)
    assert len(said) == 1 and said[0].startswith("JSON decode error loading checkpoint latest.json: JSONDecodeError: "), said


def test_a_checkpoint_that_is_no_checkpoint_is_said_by_the_class_of_the_error_alone_and_the_file_by_its_name(caplog):
    """The validation error of Pydantic was printed whole, a paragraph. Its text ends with the address of the documentation of
    Pydantic, and ``error_text`` drops the message of an error that names an address: the class alone remains."""
    etl = SimpleTestETL(name="checkpoint_not_one", retry_delay=0)
    (etl.checkpoint_dir / "latest.json").write_text(NOT_A_CHECKPOINT, encoding="utf-8")

    with caplog.at_level(logging.WARNING), pytest.raises(CheckpointError):
        etl._load_checkpoint()

    assert _said_by_the_etl(caplog, etl) == ["Pydantic validation error loading checkpoint latest.json: ValidationError"]


@pytest.mark.parametrize(
    ("how", "said"),
    [
        ("cannot be written", "I/O error saving checkpoint latest.json: PermissionError: [Errno 13] Permission denied"),
        ("cannot be serialized", "Serialization error saving checkpoint latest.json: TypeError: Object of type set is not JSON serializable"),
    ],
)
def test_a_checkpoint_that_cannot_be_saved_says_the_class_of_the_error_and_the_file_by_its_name(monkeypatch, caplog, how: str, said: str):
    class UnserializableCheckpoint(ETLCheckpoint):
        def model_dump_json(self, **kwargs):
            raise TypeError("Object of type set is not JSON serializable")

    etl = SimpleTestETL(name="checkpoint_not_saved", retry_delay=0)
    checkpoint_class = UnserializableCheckpoint if how == "cannot be serialized" else ETLCheckpoint
    checkpoint = checkpoint_class(etl_name=etl.name, checkpoint_id="page_1", timestamp=utc_now())
    if how == "cannot be written":
        _refusing(monkeypatch, "write_text", etl.checkpoint_dir / "latest.json", PermissionError(13, "Permission denied"))

    with caplog.at_level(logging.WARNING), pytest.raises(CheckpointError):  # it raises as it always did
        etl._save_checkpoint(checkpoint)

    assert _said_by_the_etl(caplog, etl) == [said]


def test_the_purge_says_each_file_it_skips_by_its_name_under_the_output_folder_and_goes_on(monkeypatch, caplog):
    """The name alone for a file at the top of the output folder, and the folder of one below: that is what the full path adds."""
    etl = SimpleTestETL(name="purge_skips", retry_delay=0)
    aged = time.time() - 400 * 86400  # older than any setting allows: 90 days by default, 730 at most
    files = {}
    for relative in ("old_top.json", "2026/old_nested.json", "old_gone.json", "old_latest.json"):
        path = etl.output_dir / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}", encoding="utf-8")
        os.utime(path, (aged, aged))
        files[relative] = path
    refused = [files["old_top.json"], files["2026/old_nested.json"]]
    unlink = Path.unlink

    def refusing(self: Path, *args, **kwargs):
        if self in refused:
            raise PermissionError(13, "Permission denied")
        return unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", refusing)
    with caplog.at_level(logging.WARNING):
        etl._purge_old_artifacts()

    assert sorted(_said_by_the_etl(caplog, etl)) == sorted(
        [
            "Retention purge skipped for old_top.json: PermissionError: [Errno 13] Permission denied",
            "Retention purge skipped for 2026/old_nested.json: PermissionError: [Errno 13] Permission denied",
        ]
    )
    assert [files[name].exists() for name in files] == [True, True, False, True], "the two refused stay, the third is gone, the latest file is never touched"


def test_a_purge_that_fails_as_a_whole_is_said_once_by_the_run_which_goes_on(monkeypatch, caplog):
    """The purge raises what it cannot do, and writes no line of its own: the run says the step once, and ends as it would have."""
    monkeypatch.setattr(Path, "glob", MagicMock(side_effect=OSError(5, "Input/output error")))
    etl = SimpleTestETL(name="purge_fails", retry_delay=0)

    with caplog.at_level(logging.WARNING), pytest.raises(OSError):
        etl._purge_old_artifacts()
    assert caplog.records == []

    caplog.clear()
    with caplog.at_level(logging.WARNING):
        assert etl.run().is_successful

    assert [record.getMessage() for record in caplog.records if record.getMessage().startswith("Retention")] == ["Retention step failed: OSError: [Errno 5] Input/output error"]


def test_a_purge_of_a_class_built_on_the_base_that_raises_does_not_fail_the_run(monkeypatch, caplog):
    """The base of the portals has a purge of its own. Whatever such a purge raises, the run that already loaded its records ends
    well, and says the step once."""
    etl = SimpleTestETL(name="purge_override", retry_delay=0)
    monkeypatch.setattr(etl, "_purge_old_artifacts", MagicMock(side_effect=OSError(5, "Input/output error")))

    with caplog.at_level(logging.WARNING):
        assert etl.run().is_successful

    assert [record.getMessage() for record in caplog.records if record.getMessage().startswith("Retention")] == ["Retention step failed: OSError: [Errno 5] Input/output error"]


# --- one ERROR line where the failure occurs, the rest at DEBUG (T-423) ---
#
# When a stage of ``run()`` used up its attempts, three ERROR lines went under the logger of the ETL: the stage's, the line of
# ``handle_exception`` and the timer's, which said «completed» of a run that had failed. The line nearest to the failure stays
# at ERROR, with its text; the other two go out at DEBUG. Whether a run fails does not change.

_SECONDS = re.compile(r" in \d+\.\d{3}s$")  # the seconds at the end of the line of the timer


def _said_under(etl, caplog) -> list[tuple[str, str]]:
    """``(level, message)`` for every record of the logger of the ETL, which is the logger of its timer too. The seconds at the end of a timer's line are left out."""
    return [(record.levelname, _SECONDS.sub("", record.getMessage())) for record in caplog.records if record.name == etl.logger.name]


def _timer(said: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """The lines of the timer among ``said``: when it started and when it ended."""
    return [(level, message) for level, message in said if message.startswith(("Starting operation: ", "Operation "))]


def test_a_stage_that_fails_after_its_attempts_leaves_one_error_line_and_the_rest_at_debug(simple_etl, caplog):
    """The line of the stage is the one at ERROR. The line of ``handle_exception`` keeps its text and goes out at DEBUG, and the timer says «failed», at DEBUG."""
    simple_etl.extract = MagicMock(side_effect=ETLError("the parser lost the feed"))

    with caplog.at_level(logging.DEBUG, logger=simple_etl.logger.name):
        with pytest.raises(ETLError, match="ETL process 'test_etl' failed: ETLError: the parser lost the feed"):
            simple_etl.run()

    said = _said_under(simple_etl, caplog)
    assert [(level, message) for level, message in said if level == "ERROR"] == [("ERROR", "extract failed after 4 attempts: ETLError: the parser lost the feed")]
    assert [(level, message) for level, message in said if message.startswith("Exception occurred")] == [("DEBUG", "Exception occurred in test_etl: ETLError: the parser lost the feed")]
    assert _timer(said) == [("INFO", "Starting operation: ETL_test_etl"), ("DEBUG", "Operation ETL_test_etl failed")]


def test_a_stage_whose_request_gave_up_leaves_one_error_line_and_the_rest_at_debug(monkeypatch, caplog):
    """The same with the line that says the request gave up (T-401): it is the one at ERROR."""
    etl = FetchingETL()
    _no_proxies(etl, monkeypatch)
    monkeypatch.setattr(time, "sleep", MagicMock())
    monkeypatch.setattr(requests.Session, "get", MagicMock(side_effect=_refusal()))

    with caplog.at_level(logging.DEBUG, logger=etl.logger.name):
        with pytest.raises(ETLError):
            etl.run()

    said = _said_under(etl, caplog)
    assert [(level, message) for level, message in said if level == "ERROR"] == [("ERROR", "extract failed, its request gave up: ConnectionError")]
    assert [(level, message) for level, message in said if message.startswith("Exception occurred")] == [("DEBUG", "Exception occurred in fetching_etl: ConnectionError")]
    assert _timer(said) == [("INFO", "Starting operation: ETL_fetching_etl"), ("DEBUG", "Operation ETL_fetching_etl failed")]


def test_a_run_that_fails_outside_its_stages_keeps_the_line_of_handle_exception_at_error(monkeypatch, caplog):
    """No stage said this failure: the checkpoint of the run, which it could not remove after its load. The line of ``handle_exception`` is the one that names the error, and it stays at ERROR."""
    etl = SimpleTestETL(name="stuck_checkpoint_etl")
    unlink = Path.unlink

    def refusing(self, *args, **kwargs):
        if self.parent.name == "checkpoints":  # the checkpoint of the run, removed after its load
            raise PermissionError(13, "The file is in use")
        return unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", refusing)

    with caplog.at_level(logging.DEBUG, logger=etl.logger.name):
        with pytest.raises(ETLError, match=r"PermissionError: \[Errno 13\] The file is in use"):
            etl.run()

    assert etl.load_called  # the stages went well; the run failed after them
    said = _said_under(etl, caplog)
    assert [(level, message) for level, message in said if level == "ERROR"] == [("ERROR", "Exception occurred in stuck_checkpoint_etl: PermissionError: [Errno 13] The file is in use")]
    assert _timer(said) == [("INFO", "Starting operation: ETL_stuck_checkpoint_etl"), ("DEBUG", "Operation ETL_stuck_checkpoint_etl failed")]


def test_a_successful_run_logs_no_error_and_still_logs_its_end_at_info(simple_etl, caplog):
    """The end of a run that went well keeps its line, its level and its text."""
    with caplog.at_level(logging.DEBUG, logger=simple_etl.logger.name):
        simple_etl.run()

    said = _said_under(simple_etl, caplog)
    assert not [message for level, message in said if level == "ERROR"]
    assert _timer(said) == [("INFO", "Starting operation: ETL_test_etl"), ("INFO", "Operation ETL_test_etl completed")]
    ends = [record.getMessage() for record in caplog.records if record.getMessage().startswith("Operation ETL_test_etl")]
    assert len(ends) == 1 and re.fullmatch(r"Operation ETL_test_etl completed in \d+\.\d{3}s", ends[0])


# --- the step at the start of a run (T-448) ---
#
# ``BaseETL.run()`` had no step a class built on it could take where a run starts, and such a class defines no ``run`` of its
# own (T-359): what an instance carries from one run to the next could be made whole only outside ``run()``. ``on_run_start``
# is that step, and ``run()`` is the only one that calls it.


class HookedETL(SimpleTestETL):
    """An ETL that writes down when its start hook and its first stage run, in the list the test holds."""

    def __init__(self, events: list[str], **kwargs):
        self.events = events
        super().__init__(**kwargs)

    def on_run_start(self) -> None:
        self.events.append("on_run_start")

    def extract(self) -> list[dict]:
        self.events.append("extract")
        return super().extract()


def _breaker_writes_down_when_it_is_read(etl, events: list[str], monkeypatch) -> None:
    """Make the breaker of ``etl`` add a line to ``events`` each time a run reads whether it may go on."""
    can_proceed = etl.circuit_breaker.can_proceed

    def reading() -> bool:
        events.append("circuit breaker read")
        return can_proceed()

    monkeypatch.setattr(etl.circuit_breaker, "can_proceed", reading)


def test_run_calls_the_start_hook_once_before_the_breaker_is_read_and_before_the_first_stage(monkeypatch):
    events: list[str] = []
    etl = HookedETL(events, name="hooked_etl")
    _breaker_writes_down_when_it_is_read(etl, events, monkeypatch)

    assert etl.run().is_successful

    assert events == ["on_run_start", "circuit breaker read", "extract"]


def test_run_calls_the_start_hook_when_the_breaker_skips_the_run_too(monkeypatch):
    """The skip comes after the hook: a run that starts and is skipped has made whole what its class makes whole there."""
    events: list[str] = []
    etl = HookedETL(events, name="hooked_skipped_etl")
    _breaker_writes_down_when_it_is_read(etl, events, monkeypatch)
    for _ in range(etl.circuit_breaker.failure_threshold):
        etl.circuit_breaker.record_failure()

    metrics = etl.run()  # an open breaker skips the run: exit 0, as in every ETL

    assert [detail["type"] for detail in metrics.errors_detail] == ["CircuitBreakerOpen"]
    assert events == ["on_run_start", "circuit breaker read"]


def test_a_run_that_fails_has_called_the_start_hook_too(simple_etl):
    """The hook comes before anything that can fail: a run that fails has called it, once."""
    events: list[str] = []
    simple_etl.on_run_start = lambda: events.append("on_run_start") or None
    simple_etl.extract = MagicMock(side_effect=ETLError("the parser lost the feed"))

    with pytest.raises(ETLError):
        simple_etl.run()

    assert events == ["on_run_start"]


def test_the_hook_of_the_base_class_does_nothing(simple_etl):
    """A class that defines no hook runs as before; the base says in the hook's docstring when ``run()`` calls it."""
    assert BaseETL.on_run_start(simple_etl) is None
    said = " ".join((BaseETL.on_run_start.__doc__ or "").split())
    assert "run()" in said and "circuit breaker" in said and "before the first stage" in said
