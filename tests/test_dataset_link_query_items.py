from datetime import datetime, timezone
from typing import Any, Dict, List
from unittest.mock import MagicMock, patch
from uuid import UUID

import pytest

from encord.beta.curation_query import CurationQuery, F, QueryItemsJob, QueryItemsJobState, Scope
from encord.client import LONG_POLLING_RESPONSE_RETRY_N, LONG_POLLING_SLEEP_ON_FAILURE_SECONDS, EncordClientDataset
from encord.configs import SshConfig
from encord.dataset import Dataset
from encord.exceptions import (
    QueryItemsJobFailedError,
    RequestException,
)
from encord.orm.dataset import DataLinkDuplicatesBehavior
from tests.conftest import PRIVATE_KEY

DATASET_UUID = UUID("2b6f0d63-6c1b-4bb4-9a40-0f3e1d1c4b8e")
JOB_ID = UUID("1d0c5b0e-6f0a-4c55-9a43-2a1c0f0b7d11")
ITEM_UUID = UUID("c1f0b9a4-0000-0000-0000-000000000001")
QUERY = CurationQuery(scope=Scope.folder("5f8364e8-8ccd-4f9f-9066-91e055da920d"), filters=[F.file_name.eq("a.jpg")])
ONE_DAY = 24 * 60 * 60
CREATED_AT = datetime(2026, 11, 17, 9, 30, tzinfo=timezone.utc)


def _wire_job(state: str, **overrides: Any) -> Dict[str, Any]:
    job = {
        "id": str(JOB_ID),
        "state": state,
        "createdAt": "2026-11-17T09:30:00.000Z",
        "finishedAt": None,
        "progress": {"processed": 120, "total": 200, "unit": "files"},
        "result": {
            "applied": 119,
            "skipped": None,
            "failed": 1,
            "failures": [{"itemUuid": str(ITEM_UUID), "reason": "link_failed"}],
        },
        "error": None,
    }
    job.update(overrides)
    return job


def _job(state: str, **overrides: Any) -> QueryItemsJob:
    return QueryItemsJob.from_dict(_wire_job(state, **overrides))


@pytest.fixture
def api_client() -> MagicMock:
    return MagicMock()


@pytest.fixture
def dataset_client(api_client: MagicMock) -> EncordClientDataset:
    return EncordClientDataset(querier=MagicMock(), config=SshConfig(PRIVATE_KEY), api_client=api_client)


@pytest.fixture
def sleep():
    with patch("encord.client.time.sleep") as mock_sleep:
        yield mock_sleep


# ---------------------------------------------------------------------------------------------------------------- Job


def test_job_lifts_progress_and_result_to_the_top_level() -> None:
    job = _job("pending")

    assert job.job_id == JOB_ID
    assert job.state == QueryItemsJobState.PENDING
    assert (job.created_at, job.finished_at) == (CREATED_AT, None)
    assert (job.processed, job.total, job.applied, job.skipped, job.failed) == (120, 200, 119, None, 1)
    assert [(failure.item_uuid, failure.reason) for failure in job.failures] == [(ITEM_UUID, "link_failed")]
    assert job.error is None


def test_job_maps_a_state_this_sdk_doesnt_know_to_unknown() -> None:
    assert _job("paused").state == QueryItemsJobState.UNKNOWN


def test_job_keeps_a_top_level_field_over_a_nested_key_of_the_same_name() -> None:
    job = _job("succeeded", progress={"processed": 3, "total": 3, "unit": "files", "state": "pending"})

    assert job.state == QueryItemsJobState.SUCCEEDED


def test_job_failed_error_says_how_far_the_job_got() -> None:
    job = _job("failed", error={"code": "link_failed", "message": "Some files couldn't be linked."})

    error = QueryItemsJobFailedError(job)

    assert error.job is job
    assert error.message == (
        f"Job {JOB_ID} failed after processing 120 files. 119 were applied and 1 failed. "
        "Some files couldn't be linked. (link_failed)"
    )


# -------------------------------------------------------------------------------------------------------------- Start


def test_start_sends_the_query_and_returns_the_job_id(
    dataset_client: EncordClientDataset, api_client: MagicMock
) -> None:
    api_client.post.return_value = _job("pending")

    job_id = dataset_client.link_query_items_start(DATASET_UUID, QUERY, DataLinkDuplicatesBehavior.DUPLICATE)

    assert job_id == JOB_ID
    call = api_client.post.call_args
    assert call.args == (f"datasets/{DATASET_UUID}/link-query-items",)
    assert call.kwargs["payload"].to_dict() == {
        "query": QUERY.to_dict(),
        "duplicatesBehavior": "duplicate",
    }
    assert call.kwargs["result_type"] is QueryItemsJob
    assert call.kwargs["allow_retries"] is False, "a retried start could create a second job"


def test_start_rejects_fail_before_calling_the_route(
    dataset_client: EncordClientDataset, api_client: MagicMock
) -> None:
    with pytest.raises(ValueError, match="duplicates_behavior"):
        dataset_client.link_query_items_start(DATASET_UUID, QUERY, DataLinkDuplicatesBehavior.FAIL)

    api_client.post.assert_not_called()


# --------------------------------------------------------------------------------------------------------- Get result


def _waits(api_client: MagicMock) -> List[int]:
    return [call.kwargs["params"].timeout_seconds for call in api_client.get.call_args_list]


def test_get_result_with_no_timeout_checks_once(dataset_client: EncordClientDataset, api_client: MagicMock) -> None:
    api_client.get.return_value = _job("pending")

    job = dataset_client.link_query_items_get_result(DATASET_UUID, JOB_ID, timeout_seconds=0)

    assert job.state == QueryItemsJobState.PENDING
    assert api_client.get.call_args.args == (f"datasets/{DATASET_UUID}/link-query-items/jobs/{JOB_ID}",)
    assert [call.kwargs["params"].to_dict() for call in api_client.get.call_args_list] == [{"timeoutSeconds": 0}]


def test_get_result_with_no_timeout_doesnt_retry_a_failed_check(
    dataset_client: EncordClientDataset, api_client: MagicMock, sleep: MagicMock
) -> None:
    api_client.get.side_effect = RequestException("Request failed.")

    with pytest.raises(RequestException):
        dataset_client.link_query_items_get_result(DATASET_UUID, JOB_ID, timeout_seconds=0)

    assert api_client.get.call_count == 1
    sleep.assert_not_called()


def test_get_result_doesnt_retry_when_the_delay_outlasts_the_timeout(
    dataset_client: EncordClientDataset, api_client: MagicMock, sleep: MagicMock
) -> None:
    api_client.get.side_effect = RequestException("Request failed.")

    with patch("encord.client.time.monotonic", return_value=0), pytest.raises(RequestException):
        dataset_client.link_query_items_get_result(DATASET_UUID, JOB_ID, timeout_seconds=5)

    assert api_client.get.call_count == 1
    sleep.assert_not_called()


@pytest.mark.parametrize("end_state", ["succeeded", "failed", "cancelled", "paused"])
def test_get_result_waits_a_minute_at_a_time_until_the_job_ends(
    dataset_client: EncordClientDataset, api_client: MagicMock, end_state: str
) -> None:
    """A state this SDK doesn't know (`paused` here) may be final, so waiting stops at it."""
    api_client.get.side_effect = [_job("pending"), _job("pending"), _job(end_state)]

    job = dataset_client.link_query_items_get_result(DATASET_UUID, JOB_ID, timeout_seconds=ONE_DAY)

    assert job == _job(end_state)
    assert _waits(api_client) == [60, 60, 60]


def test_get_result_last_wait_is_whatever_time_is_left(
    dataset_client: EncordClientDataset, api_client: MagicMock
) -> None:
    api_client.get.side_effect = [_job("pending"), _job("pending")]

    with patch("encord.client.time.monotonic", side_effect=[0.0, 0.0, 60.0, 60.0, 90.0]):
        job = dataset_client.link_query_items_get_result(DATASET_UUID, JOB_ID, timeout_seconds=90)

    assert job.state == QueryItemsJobState.PENDING
    assert _waits(api_client) == [60, 30]


def test_get_result_rides_out_a_brief_request_failure(
    dataset_client: EncordClientDataset, api_client: MagicMock, sleep: MagicMock
) -> None:
    api_client.get.side_effect = [RequestException("Request failed."), _job("succeeded")]

    assert dataset_client.link_query_items_get_result(DATASET_UUID, JOB_ID, ONE_DAY).state == (
        QueryItemsJobState.SUCCEEDED
    )
    sleep.assert_called_once_with(LONG_POLLING_SLEEP_ON_FAILURE_SECONDS)


def test_get_result_raises_after_repeated_failures(
    dataset_client: EncordClientDataset, api_client: MagicMock, sleep: MagicMock
) -> None:
    api_client.get.side_effect = RequestException("Request failed.")

    with pytest.raises(RequestException):
        dataset_client.link_query_items_get_result(DATASET_UUID, JOB_ID, ONE_DAY)

    assert api_client.get.call_count == LONG_POLLING_RESPONSE_RETRY_N


# ------------------------------------------------------------------------------------------------------- Dataset API


@pytest.fixture
def dataset(dataset_client: EncordClientDataset) -> Dataset:
    return Dataset(dataset_client, MagicMock(dataset_hash=str(DATASET_UUID)))


def test_link_query_items_starts_the_job_and_waits_for_it(dataset: Dataset, api_client: MagicMock) -> None:
    api_client.post.return_value = _job("pending")
    api_client.get.return_value = _job("succeeded")

    job = dataset.link_query_items(QUERY)

    assert job.state == QueryItemsJobState.SUCCEEDED
    assert api_client.post.call_args.kwargs["payload"].to_dict() == {
        "query": QUERY.to_dict(),
        "duplicatesBehavior": "skip",
    }
    assert api_client.get.call_args.args == (f"datasets/{DATASET_UUID}/link-query-items/jobs/{JOB_ID}",)


def test_link_query_items_raises_when_the_job_fails(dataset: Dataset, api_client: MagicMock) -> None:
    failed = _job("failed", error={"code": "link_failed", "message": "Some files couldn't be linked."})
    api_client.post.return_value = _job("pending")
    api_client.get.return_value = failed

    with pytest.raises(QueryItemsJobFailedError) as exc_info:
        dataset.link_query_items(QUERY)

    assert exc_info.value.job == failed


def test_link_query_items_returns_a_cancelled_job(dataset: Dataset, api_client: MagicMock) -> None:
    """Only `failed` raises: a cancelled job is returned with its `cancelled` state."""
    api_client.post.return_value = _job("pending")
    api_client.get.return_value = _job("cancelled")

    assert dataset.link_query_items(QUERY).state == QueryItemsJobState.CANCELLED
