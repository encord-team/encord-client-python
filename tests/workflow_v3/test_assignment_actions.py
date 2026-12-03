import pytest

from encord.exceptions import (
    EncordException,
    ResourceExistsError,
)
from encord.http.v2.payloads import Page
from encord.orm import tasks_v3 as dto
from encord.workflow_v3 import (
    AnnotationTask,
    ManualTask,
    ReviewTask,
    SkipStage,
    SkipTask,
    StaleTaskError,
    TaskStatus,
)
from tests.workflow_v3.helpers import _workflow


@pytest.mark.parametrize("keyword", [False, True], ids=["positional", "keyword"])
@pytest.mark.parametrize(
    "stage_type,task_class",
    [
        ("ANNOTATION", AnnotationTask),
        ("REVIEW", ReviewTask),
        ("SKIP", SkipTask),
    ],
)
def test_manual_assignment_returns_none_without_refreshing_or_mutating_the_snapshot(
    workflow_v3_payload, task_payload, keyword, stage_type, task_class
) -> None:
    assignee = "alice@example.com"
    workflow, api = _workflow(workflow_v3_payload)
    task_payload["stageType"] = stage_type
    api.get.return_value = dto.TaskDTO.from_dict(task_payload)
    original = workflow.get_task(id=task_payload["id"])
    assert isinstance(original, ManualTask)
    assert type(original) is task_class
    assignment = original.assignment
    api.reset_mock()
    api.post.return_value = None

    assigned = original.assign(assignee=assignee) if keyword else original.assign(assignee)

    assert assigned is None
    assert original.assignment is assignment
    api.get.assert_not_called()
    assert api.post.call_args.args[0].endswith(f"tasks/{original.id}/assign")
    assert api.post.call_args.kwargs["payload"].assignee == assignee
    assert api.post.call_args.kwargs["allow_retries"] is False
    assert api.post.call_args.kwargs["result_type"] is None
    assert api.post.call_args.kwargs["allow_none"] is True


@pytest.mark.parametrize("payload", [{}, {"assignee": None}])
def test_assignment_payload_requires_an_email(payload) -> None:
    with pytest.raises(EncordException, match="assignee"):
        dto.AssignTaskPayload.from_dict(payload)


@pytest.mark.parametrize(("stage_type", "task_class"), [("ANNOTATION", AnnotationTask), ("SKIP", SkipTask)])
@pytest.mark.parametrize(
    "assignment",
    [
        None,
        {"assignedTo": None, "assignedAt": None},
        {
            "assignedTo": "user-hash",
            "assignedAt": "2026-10-23T10:00:02Z",
        },
    ],
)
def test_release_identifies_only_the_visit_even_for_unassigned_or_historical_snapshots(
    workflow_v3_payload, task_payload, assignment, stage_type, task_class
) -> None:
    workflow, api = _workflow(workflow_v3_payload)
    task_payload.update(stageType=stage_type, assignment=assignment, status="done")
    api.get.return_value = dto.TaskDTO.from_dict(task_payload)
    original = workflow.get_task(id=task_payload["id"])
    assert type(original) is task_class
    api.reset_mock()
    before = original.assignment

    original.release()

    assert api.post.call_args.args[0].endswith(f"tasks/{original.id}/release")
    assert api.post.call_args.kwargs["payload"] is None
    assert original.assignment is before
    assert original.status is TaskStatus.DONE
    assert api.post.call_args.kwargs["allow_retries"] is False
    assert api.post.call_args.kwargs["result_type"] is None
    api.get.assert_not_called()


def test_skip_tasks_from_the_live_queue_can_be_released_in_bulk(workflow_v3_payload, task_payload) -> None:
    workflow, api = _workflow(workflow_v3_payload)
    stage = workflow.get_stage(name="SKIP", type_=SkipStage)
    task_payload.update(stageType="SKIP", stageId=str(stage.id))
    api.get.return_value = Page[dto.TaskDTO].from_dict({"results": [task_payload]})
    api.post.return_value = None

    tasks = list(stage.get_tasks(statuses=[TaskStatus.ENTERED]))
    result = workflow.release_tasks(tasks)

    [task] = tasks
    assert isinstance(task, SkipTask)
    assert result is None
    api.get.assert_called_once()
    assert api.get.call_args.args[0].endswith(f"stages/{stage.id}/tasks")
    api.post.assert_called_once()
    assert api.post.call_args.args[0].endswith("/workflow-v3/tasks/release")
    assert api.post.call_args.kwargs["payload"].task_ids == [task.id]


@pytest.mark.parametrize("stage_type", ["ANNOTATION", "SKIP"])
@pytest.mark.parametrize("operation,args", [("assign", ("alice@example.com",)), ("release", ())])
def test_manual_actions_report_stale_visits_with_context(
    workflow_v3_payload, task_payload, operation, args, stage_type
) -> None:
    workflow, api = _workflow(workflow_v3_payload)
    task_payload["stageType"] = stage_type
    api.get.return_value = dto.TaskDTO.from_dict(task_payload)
    task = workflow.get_task(id=task_payload["id"])
    conflict = ResourceExistsError("Opaque error message")
    api.post.side_effect = conflict

    with pytest.raises(StaleTaskError) as error:
        getattr(task, operation)(*args)

    assert error.value.__cause__ is conflict
    assert error.value.context is conflict.context
    assert "Opaque error message" in error.value.message
    assert str(task.id) in error.value.message
    assert str(task._client.project_id) in error.value.message


@pytest.mark.parametrize("stage_type", ["START", "EXTERNAL", "COMPLETE", "FUTURE_STAGE"])
def test_nonmanual_work_has_no_assignment_or_release_methods(workflow_v3_payload, task_payload, stage_type) -> None:
    workflow, api = _workflow(workflow_v3_payload)
    task_payload["stageType"] = stage_type
    api.get.return_value = dto.TaskDTO.from_dict(task_payload)

    task = workflow.get_task(id=task_payload["id"])

    assert not hasattr(task, "assign")
    assert not hasattr(task, "release")
