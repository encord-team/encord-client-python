"""Transport for task priority and movement."""

from typing import Dict, Optional, Sequence, Union
from uuid import UUID

from encord.exceptions import ResourceExistsError
from encord.orm import tasks_v3 as dto
from encord.utilities.hash_utilities import convert_to_uuid
from encord.workflow_v3._client import WorkflowClient
from encord.workflow_v3.exceptions import StaleTaskError


def set_task_priorities(client: WorkflowClient, task_ids: Sequence[UUID], *, priority: float) -> None:
    if not task_ids:
        raise ValueError("Set the priority for at least one task.")
    if not 0 <= priority <= 1:
        raise ValueError("Priority must be a number from 0 to 1.")
    try:
        client.api_client.patch(
            f"projects/{client.project_id}/workflow-v3/tasks/priority",
            params=None,
            payload=dto.SetTaskPrioritiesPayload(
                priorities=[dto.TaskPriority(task_id=task_id, priority=priority) for task_id in task_ids]
            ),
            result_type=None,
            allow_retries=False,
        )
    except ResourceExistsError as exc:
        raise StaleTaskError(
            f"Cannot set task priorities in project {client.project_id}: {exc.message}",
            context=exc.context,
        ) from exc


def move_tasks(
    client: WorkflowClient,
    task_ids: Sequence[UUID],
    *,
    destination_stage_id: Union[UUID, str],
    assignee: Optional[str],
    unassigned: bool,
) -> Dict[UUID, UUID]:
    if not task_ids:
        raise ValueError("Move at least one task.")
    if assignee is not None and unassigned:
        raise ValueError("Specify either assignee or unassigned.")
    if assignee == "UNASSIGNED":
        raise ValueError("assignee must be an email address. Use unassigned=True to leave tasks unassigned.")
    try:
        result = client.api_client.post(
            f"projects/{client.project_id}/workflow-v3/tasks/move",
            params=None,
            payload=dto.MoveTasksPayload(
                task_ids=list(task_ids),
                destination_stage_id=convert_to_uuid(destination_stage_id),
                assignment="UNASSIGNED" if unassigned else assignee,
            ),
            result_type=dto.MoveTasksResult,
            allow_retries=False,
        )
    except ResourceExistsError as exc:
        raise StaleTaskError(
            f"Cannot move tasks in project {client.project_id}: {exc.message}",
            context=exc.context,
        ) from exc
    return {task.source_task_id: task.new_task_id for task in result.moved_tasks}
