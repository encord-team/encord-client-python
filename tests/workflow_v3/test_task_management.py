from uuid import UUID

import pytest

from encord.exceptions import ResourceExistsError
from encord.orm import tasks_v3 as dto
from encord.workflow_v3 import StaleTaskError
from tests.workflow_v3.helpers import _workflow


@pytest.fixture
def annotation_tasks(workflow_v3_payload, task_payload):
    workflow, api = _workflow(workflow_v3_payload)
    first_payload = {**task_payload, "stageType": "ANNOTATION"}
    second_payload = {**first_payload, "id": str(UUID(int=981))}
    api.get.side_effect = [dto.TaskDTO.from_dict(payload) for payload in (first_payload, second_payload)]
    tasks = [workflow.get_task(id=payload["id"]) for payload in (first_payload, second_payload)]
    api.reset_mock()
    return workflow, api, tasks


@pytest.mark.parametrize(
    ("set_priorities", "selected_count"),
    [
        (lambda workflow, tasks: tasks[0].set_priority(0.8), 1),
        (lambda workflow, tasks: workflow.set_task_priorities(tasks, priority=0.8), 2),
    ],
    ids=["single", "bulk"],
)
def test_priority_uses_one_batch_request_and_leaves_task_snapshots_unchanged(
    annotation_tasks, set_priorities, selected_count
) -> None:
    workflow, api, tasks = annotation_tasks
    original_priorities = [task.priority for task in tasks]

    set_priorities(workflow, tasks)

    assert [task.priority for task in tasks] == original_priorities
    api.get.assert_not_called()
    api.patch.assert_called_once()
    assert api.patch.call_args.args[0].endswith("/tasks/priority")
    kwargs = api.patch.call_args.kwargs
    assert kwargs["payload"].to_dict() == {
        "priorities": [{"taskId": str(task.id), "priority": 0.8} for task in tasks[:selected_count]]
    }
    assert kwargs["allow_retries"] is False


@pytest.mark.parametrize("priority", [-0.1, 1.1, float("nan")], ids=["below-zero", "above-one", "nan"])
@pytest.mark.parametrize(
    "set_priority",
    [
        lambda workflow, tasks, priority: tasks[0].set_priority(priority),
        lambda workflow, tasks, priority: workflow.set_task_priorities(tasks, priority=priority),
    ],
    ids=["single", "bulk"],
)
def test_invalid_priorities_raise_before_sending_a_request(annotation_tasks, set_priority, priority) -> None:
    workflow, api, tasks = annotation_tasks

    with pytest.raises(ValueError, match="Priority must be a number from 0 to 1"):
        set_priority(workflow, tasks, priority)

    api.patch.assert_not_called()


@pytest.mark.parametrize(
    ("options", "assignment_payload"),
    [({}, {}), ({"unassigned": True}, {"assignment": "UNASSIGNED"})],
    ids=["destination-rule", "unassigned"],
)
def test_single_move_accepts_a_string_stage_id_and_returns_the_new_task_id(
    annotation_tasks, options, assignment_payload
) -> None:
    _, api, (task, _) = annotation_tasks
    stage_id = str(UUID(int=982))
    new_task_id = UUID(int=983)
    api.post.return_value = dto.MoveTasksResult.from_dict(
        {"movedTasks": [{"sourceTaskId": str(task.id), "newTaskId": str(new_task_id)}]}
    )
    original_stage = task.stage_id

    result = task.move(destination_stage_id=stage_id, **options)

    assert result == new_task_id
    assert task.stage_id == original_stage
    api.get.assert_not_called()
    api.post.assert_called_once()
    assert api.post.call_args.args[0].endswith("/tasks/move")
    kwargs = api.post.call_args.kwargs
    assert kwargs["payload"].to_dict() == {
        "taskIds": [str(task.id)],
        "destinationStageId": stage_id,
        **assignment_payload,
    }
    assert kwargs["allow_retries"] is False


def test_bulk_move_returns_new_visits_by_source_task_id(annotation_tasks) -> None:
    workflow, api, (first, second) = annotation_tasks
    stage_id = UUID(int=982)
    ids = {second.id: UUID(int=984), first.id: UUID(int=983)}
    api.post.return_value = dto.MoveTasksResult.from_dict(
        {
            "movedTasks": [
                {"sourceTaskId": str(source), "newTaskId": str(destination)} for source, destination in ids.items()
            ]
        }
    )
    assignee = "reviewer@example.com"

    result = workflow.move_tasks([first, second], destination_stage_id=stage_id, assignee=assignee)

    assert result == ids
    api.get.assert_not_called()
    api.post.assert_called_once()
    assert api.post.call_args.args[0].endswith("/tasks/move")
    kwargs = api.post.call_args.kwargs
    assert kwargs["payload"].to_dict() == {
        "taskIds": [str(first.id), str(second.id)],
        "destinationStageId": str(stage_id),
        "assignment": assignee,
    }
    assert kwargs["allow_retries"] is False


def test_move_rejects_both_assignment_overrides_without_sending_request(workflow_v3_payload, task_payload) -> None:
    workflow, api = _workflow(workflow_v3_payload)
    api.get.return_value = dto.TaskDTO.from_dict(task_payload)
    task = workflow.get_task(id=task_payload["id"])

    with pytest.raises(ValueError, match="either assignee or unassigned"):
        task.move(destination_stage_id=UUID(int=982), assignee="reviewer@example.com", unassigned=True)

    api.post.assert_not_called()


def test_move_rejects_unassigned_as_an_assignee_email_without_sending_request(annotation_tasks) -> None:
    _, api, (task, _) = annotation_tasks

    with pytest.raises(ValueError, match="assignee must be an email address"):
        task.move(destination_stage_id=UUID(int=982), assignee="UNASSIGNED")

    api.post.assert_not_called()


def test_bulk_assign_posts_one_email_and_leaves_task_snapshots_unchanged(annotation_tasks) -> None:
    workflow, api, tasks = annotation_tasks
    original_assignments = [task.assignment for task in tasks]

    result = workflow.assign_tasks(tasks, assignee="annotator@example.com")

    assert result is None
    assert [task.assignment for task in tasks] == original_assignments
    api.post.assert_called_once()
    assert api.post.call_args.args[0].endswith("/tasks/assign")
    kwargs = api.post.call_args.kwargs
    assert kwargs["payload"].to_dict() == {
        "taskIds": [str(task.id) for task in tasks],
        "assignee": "annotator@example.com",
    }
    assert kwargs["allow_retries"] is False


def test_bulk_assign_maps_stale_responses_to_stale_task_error(annotation_tasks) -> None:
    workflow, api, (task, _) = annotation_tasks
    api.post.side_effect = ResourceExistsError(f"Task {task.id} is not live.")

    with pytest.raises(StaleTaskError):
        workflow.assign_tasks([task], assignee="annotator@example.com")


@pytest.mark.parametrize(
    ("action", "transport"),
    [
        (lambda task: task.set_priority(0.8), "patch"),
        (lambda task: task.move(destination_stage_id=UUID(int=982)), "post"),
    ],
    ids=["priority", "move"],
)
def test_single_task_management_maps_stale_responses_to_stale_task_error(
    workflow_v3_payload, task_payload, action, transport
) -> None:
    workflow, api = _workflow(workflow_v3_payload)
    api.get.return_value = dto.TaskDTO.from_dict(task_payload)
    task = workflow.get_task(id=task_payload["id"])
    getattr(api, transport).side_effect = ResourceExistsError(f"Task {task.id} is not live.")

    with pytest.raises(StaleTaskError):
        action(task)


@pytest.mark.parametrize(
    "action",
    [
        lambda workflow: workflow.set_task_priorities([], priority=0.8),
        lambda workflow: workflow.move_tasks([], destination_stage_id=UUID(int=982)),
        lambda workflow: workflow.assign_tasks([], assignee="annotator@example.com"),
    ],
    ids=["priority", "move", "assign"],
)
def test_empty_task_management_batches_fail_before_sending_a_request(workflow_v3_payload, action) -> None:
    workflow, api = _workflow(workflow_v3_payload)

    with pytest.raises(ValueError, match="at least one task"):
        action(workflow)

    api.post.assert_not_called()
    api.patch.assert_not_called()
