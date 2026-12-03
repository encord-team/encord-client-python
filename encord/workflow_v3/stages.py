"""Stage types in a read-only workflow graph snapshot."""

from dataclasses import dataclass, field
from typing import ClassVar, Generic, Iterator, Literal, Optional, Sequence, Tuple, TypeVar, Union, cast
from uuid import UUID

from encord.orm.tasks_v3 import TaskSort, TaskStatus
from encord.orm.workflow_v3 import StageType
from encord.workflow_v3 import _submission_actions, _task_reads
from encord.workflow_v3._client import WorkflowClient
from encord.workflow_v3.pathways import Pathway
from encord.workflow_v3.settings import (
    AnnotationStageSettingsV1,
    ArchiveStageSettingsV1,
    CollaboratorRouterStageSettingsV1,
    CompleteStageSettingsV1,
    ExternalStageSettingsV1,
    PercentageRouterStageSettingsV1,
    ReviewStageSettingsV1,
    Settings,
    SkipStageSettingsV1,
    StartStageSettingsV1,
    UnknownStageSettings,
)
from encord.workflow_v3.tasks import AnnotationTask, ExternalTask, ReviewTask, SkipTask, Task

SettingsT = TypeVar("SettingsT", bound=Settings)
TaskT = TypeVar("TaskT", bound=Task, covariant=True)


@dataclass(frozen=True, repr=False)
class Stage(Generic[SettingsT, TaskT]):
    """Identity and outgoing connections for one stage in the loaded graph."""

    _client: WorkflowClient = field(repr=False, compare=False)
    id: UUID
    name: str
    settings: SettingsT
    pathways: Tuple[Pathway, ...]
    stage_type: ClassVar[StageType]

    def __repr__(self) -> str:
        return f"{type(self).__name__}(id='{self.id}', name={self.name!r})"

    def get_tasks(
        self,
        *,
        statuses: Optional[Sequence[TaskStatus]] = None,
        sort: Optional[TaskSort] = None,
        data_hashes: Optional[Sequence[Union[str, UUID]]] = None,
        dataset_hashes: Optional[Sequence[Union[str, UUID]]] = None,
        data_title: Optional[str] = None,
    ) -> Iterator[TaskT]:
        """Iterate permitted current tasks, fetching pages lazily without assigning work.

        Tasks must match every filter. List filters match any value in the list.
        Hash filters match the target's own identifiers. A subset does not match
        the hash of a member file. The title filter matches a literal, case-insensitive
        substring and requires four consecutive letters or digits.

        Invalid status and sort values raise at call time. Backend validation
        and requests happen during iteration, and the queue can change between
        pages. Terminal stages order by newest arrival and reject status and sort filters.
        """
        return cast(
            Iterator[TaskT],
            _task_reads.list_tasks(
                self._client,
                self.id,
                statuses=statuses,
                sort=sort,
                data_hashes=data_hashes,
                dataset_hashes=dataset_hashes,
                data_title=data_title,
            ),
        )


class _ManualStage(Stage[SettingsT, TaskT]):
    def get_tasks(
        self,
        *,
        statuses: Optional[Sequence[TaskStatus]] = None,
        sort: Optional[TaskSort] = None,
        data_hashes: Optional[Sequence[Union[str, UUID]]] = None,
        dataset_hashes: Optional[Sequence[Union[str, UUID]]] = None,
        data_title: Optional[str] = None,
        assignee_emails: Optional[Sequence[str]] = None,
        assignee_ids: Optional[Sequence[str]] = None,
    ) -> Iterator[TaskT]:
        """List current tasks as in Stage.get_tasks(), with optional assignee filtering.

        Pass either assignee emails or user IDs from `task.assignment.assigned_to`.
        """
        return cast(
            Iterator[TaskT],
            _task_reads.list_tasks(
                self._client,
                self.id,
                statuses=statuses,
                sort=sort,
                data_hashes=data_hashes,
                dataset_hashes=dataset_hashes,
                data_title=data_title,
                assignee_emails=assignee_emails,
                assignee_ids=assignee_ids,
            ),
        )


@dataclass(frozen=True, repr=False)
class StartStage(Stage[Union[StartStageSettingsV1, UnknownStageSettings], Task]):
    """Background processing at workflow entry."""

    stage_type: ClassVar[Literal[StageType.START]] = StageType.START


@dataclass(frozen=True, repr=False)
class AnnotationStage(_ManualStage[Union[AnnotationStageSettingsV1, UnknownStageSettings], AnnotationTask]):
    """Manual annotation of targets."""

    stage_type: ClassVar[Literal[StageType.ANNOTATION]] = StageType.ANNOTATION

    def submit_tasks(
        self,
        tasks: Sequence[AnnotationTask],
        *,
        pathway_id: Optional[Union[UUID, str]] = None,
        pathway_name: Optional[str] = None,
        comment: Optional[str] = None,
    ) -> None:
        """Submit Annotation tasks at this stage atomically; save labels separately first.

        Pathway selection, comments and permissions follow AnnotationTask.submit().
        One pathway and optional comment apply to every task. Empty batches raise
        ValueError; the backend enforces batch limits. Leaves snapshots unchanged;
        sent requests are not automatically retried.
        """
        _submission_actions.submit_tasks(
            self._client,
            self.id,
            [task.id for task in tasks],
            pathway_id=pathway_id,
            pathway_name=pathway_name,
            comment=comment,
        )


@dataclass(frozen=True, repr=False)
class ReviewStage(_ManualStage[Union[ReviewStageSettingsV1, UnknownStageSettings], ReviewTask]):
    """Manual review of targets and labels."""

    stage_type: ClassVar[Literal[StageType.REVIEW]] = StageType.REVIEW

    def submit_tasks(
        self,
        tasks: Sequence[ReviewTask],
        *,
        pathway_id: Optional[Union[UUID, str]] = None,
        pathway_name: Optional[str] = None,
        comment: Optional[str] = None,
    ) -> None:
        """Submit tasks atomically without changing individual label decisions.

        Tasks must be at this stage. Pathway selection, comments and permissions
        follow ReviewTask.submit(). One pathway and optional comment apply to every
        task. Empty batches raise ValueError; the backend enforces batch limits.
        Leaves snapshots unchanged; sent requests are not automatically retried.
        """
        _submission_actions.submit_tasks(
            self._client,
            self.id,
            [task.id for task in tasks],
            pathway_id=pathway_id,
            pathway_name=pathway_name,
            comment=comment,
        )


@dataclass(frozen=True, repr=False)
class ExternalStage(Stage[Union[ExternalStageSettingsV1, UnknownStageSettings], ExternalTask]):
    """Work held for an external integration."""

    stage_type: ClassVar[Literal[StageType.EXTERNAL]] = StageType.EXTERNAL

    def submit_tasks(
        self,
        tasks: Sequence[ExternalTask],
        *,
        pathway_id: Optional[Union[UUID, str]] = None,
        pathway_name: Optional[str] = None,
    ) -> None:
        """Submit External tasks at this stage atomically through one pathway.

        Pathway selection and permissions follow ExternalTask.submit(). Empty
        batches raise ValueError; the backend enforces batch limits.
        Leaves snapshots unchanged; sent requests are not automatically retried.
        """
        _submission_actions.submit_tasks(
            self._client,
            self.id,
            [task.id for task in tasks],
            pathway_id=pathway_id,
            pathway_name=pathway_name,
        )


@dataclass(frozen=True, repr=False)
class CompleteStage(Stage[Union[CompleteStageSettingsV1, UnknownStageSettings], Task]):
    """Terminal stage for the Complete outcome."""

    stage_type: ClassVar[Literal[StageType.COMPLETE]] = StageType.COMPLETE


@dataclass(frozen=True, repr=False)
class ArchiveStage(Stage[Union[ArchiveStageSettingsV1, UnknownStageSettings], Task]):
    """Terminal stage for the Archive outcome."""

    stage_type: ClassVar[Literal[StageType.ARCHIVE]] = StageType.ARCHIVE


@dataclass(frozen=True, repr=False)
class SkipStage(_ManualStage[Union[SkipStageSettingsV1, UnknownStageSettings], SkipTask]):
    """A live holding queue for project managers."""

    stage_type: ClassVar[Literal[StageType.SKIP]] = StageType.SKIP


@dataclass(frozen=True, repr=False)
class PercentageRouterStage(Stage[Union[PercentageRouterStageSettingsV1, UnknownStageSettings], Task]):
    """Targets are routed by the configured pathway allocations."""

    stage_type: ClassVar[Literal[StageType.PERCENTAGE_ROUTER]] = StageType.PERCENTAGE_ROUTER


@dataclass(frozen=True, repr=False)
class CollaboratorRouterStage(Stage[Union[CollaboratorRouterStageSettingsV1, UnknownStageSettings], Task]):
    """Route targets using the user who last processed them at a manual stage."""

    stage_type: ClassVar[Literal[StageType.COLLABORATOR_ROUTER]] = StageType.COLLABORATOR_ROUTER


@dataclass(frozen=True, repr=False)
class UnknownStage(Stage[UnknownStageSettings, Task]):
    """An unfamiliar stage available for discovery, not specialized operations."""

    raw_stage_type: str
    stage_type: ClassVar[Literal[StageType.UNKNOWN]] = StageType.UNKNOWN


WorkflowStage = Union[
    StartStage,
    AnnotationStage,
    ReviewStage,
    ExternalStage,
    CompleteStage,
    ArchiveStage,
    SkipStage,
    PercentageRouterStage,
    CollaboratorRouterStage,
    UnknownStage,
]
