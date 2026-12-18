import json
from typing import Any, Dict, Optional
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse
from uuid import UUID

import pytest
from requests import PreparedRequest, Response
from requests.adapters import HTTPAdapter

from encord.configs import BearerConfig
from encord.http.v2.api_client import ApiClient
from encord.issues.issue_client import FileIssue, TaskIssues
from encord.orm.tasks_v3 import TaskDTO
from encord.orm.workflow_v3 import WorkflowV3DTO
from encord.workflow_v3 import Workflow
from tests.workflow_v3.helpers import _workflow


def test_task_issues_use_the_label_branch_for_creation_listing_and_deletion(
    workflow_v3_payload: Dict[str, Any], task_payload: Dict[str, Any]
) -> None:
    project_id = UUID(int=10000)
    data_id = str(UUID(int=123))
    issue_id = str(UUID(int=124))
    branch_name = "encord-training/example"
    task_payload["target"]["dataId"] = data_id
    task_payload["labelBranchName"] = branch_name
    task_id = task_payload["id"]
    issues_path = f"/projects/{project_id}/issues"
    requests: dict[str, PreparedRequest] = {}

    def send(_adapter: HTTPAdapter, request: PreparedRequest, **kwargs: Any) -> Response:
        assert request.url is not None
        url = urlparse(request.url)
        payload: Optional[Dict[str, Any]] = None
        if request.method == "GET" and url.path.endswith(f"/tasks/{task_id}"):
            operation = "get_task"
            payload = task_payload
        elif request.method == "GET" and url.path.endswith(issues_path):
            if "pageToken" in parse_qs(url.query):
                operation = "list_second_page"
                payload = {
                    "results": [
                        {
                            "type": "dataUnit",
                            "dataUuid": data_id,
                            "uuid": issue_id,
                            "comments": [],
                            "tags": [],
                            "resolutionHistory": [],
                        }
                    ]
                }
            else:
                operation = "list_first_page"
                payload = {"results": [], "nextPageToken": "next"}
        elif request.method == "POST" and url.path.endswith(issues_path):
            operation = "create"
        elif request.method == "POST" and url.path.endswith(f"{issues_path}/delete"):
            operation = "delete"
        else:
            raise AssertionError(f"Unexpected request: {request.method} {url.path}")

        assert operation not in requests
        requests[operation] = request
        response = Response()
        response.status_code = 200
        response.request = request
        response._content = json.dumps(payload).encode()
        return response

    workflow = Workflow(ApiClient(BearerConfig("test")), project_id, WorkflowV3DTO.from_dict(workflow_v3_payload))

    with patch.object(HTTPAdapter, "send", autospec=True, side_effect=send):
        issues = workflow.get_task(id=task_id).issues
        issues.add_file_issue("Check the labels.", issue_tags=[])
        (issue,) = issues.list()
        issues.delete([issue])

    assert isinstance(issues, TaskIssues)
    assert isinstance(issue, FileIssue)
    assert issue.uuid == UUID(issue_id)
    create = requests["create"]
    first_page = requests["list_first_page"]
    second_page = requests["list_second_page"]
    delete = requests["delete"]
    assert create.url is not None and first_page.url is not None and second_page.url is not None
    assert delete.url is not None
    assert not urlparse(create.url).query
    create_body = json.loads(create.body)
    assert create_body["issues"][0]["anchor"]["dataUuid"] == data_id
    assert create_body["issues"][0]["taskUuid"] == task_id
    assert create_body["labelBranchName"] == branch_name
    expected = {"dataUnitId": [data_id], "labelBranchName": [branch_name]}
    assert parse_qs(urlparse(first_page.url).query) == expected
    assert parse_qs(urlparse(second_page.url).query) == {**expected, "pageToken": ["next"]}
    assert not urlparse(delete.url).query
    assert json.loads(delete.body) == {
        "issueUuids": [issue_id],
        "scope": {"dataUnitId": data_id, "labelBranchName": branch_name},
    }


def test_creating_an_issue_requires_the_task_label_branch(
    workflow_v3_payload: Dict[str, Any], task_payload: Dict[str, Any]
) -> None:
    workflow, api = _workflow(workflow_v3_payload)
    task_payload["target"]["dataId"] = str(UUID(int=123))
    task_payload["labelBranchName"] = None
    api.get.return_value = TaskDTO.from_dict(task_payload)
    task = workflow.get_task(id=task_payload["id"])

    with pytest.raises(ValueError, match="backend must provide the task's label branch"):
        task.issues.add_file_issue("Check the labels.", issue_tags=[])

    api.post.assert_not_called()


def test_workflow_v3_issue_deletion_sends_one_scoped_batch_even_above_the_server_limit(
    workflow_v3_payload: Dict[str, Any], task_payload: Dict[str, Any]
) -> None:
    workflow, api = _workflow(workflow_v3_payload)
    data_id = UUID(int=123)
    task_payload["target"]["dataId"] = str(data_id)
    task_payload["labelBranchName"] = "main"
    api.get.return_value = TaskDTO.from_dict(task_payload)
    issues = workflow.get_task(id=task_payload["id"]).issues
    issue_ids = [UUID(int=i) for i in range(1, 1002)]

    issues.delete(issue_ids)

    api.post.assert_called_once()
    request = api.post.call_args.kwargs
    assert request["payload"].issue_uuids == issue_ids
    assert request["payload"].scope.data_unit_id == data_id
    assert request["payload"].scope.label_branch_name == "main"
    assert request["allow_retries"] is False


def test_accessing_slice_task_issues_raises_before_sending_an_issue_request(
    workflow_v3_payload: Dict[str, Any], task_payload: Dict[str, Any]
) -> None:
    workflow, api = _workflow(workflow_v3_payload)
    task_payload["target"].update(targetType="data_unit_slice", qualifierName="slice")
    api.get.return_value = TaskDTO.from_dict(task_payload)
    task = workflow.get_task(id=task_payload["id"])

    with pytest.raises(ValueError, match="data_unit_slice"):
        _ = task.issues

    assert api.get.call_count == 1
    api.post.assert_not_called()
