from __future__ import annotations

import datetime
from collections import OrderedDict
from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Any, Dict, List, Optional, Tuple, Union
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from encord.exceptions import WrongProjectTypeError
from encord.orm import base_orm
from encord.orm.analytics import CamelStrEnum
from encord.orm.base_dto import BaseDTO
from encord.orm.workflow import WorkflowDTO
from encord.orm.workflow_v3 import WorkflowV3DTO
from encord.utilities.project_user import ProjectUserRole


class Project(base_orm.BaseORM):
    """DEPRECATED - prefer using the `encord.project.Project` class instead.

    A project defines a label ontology and is a collection of datasets and label rows.

    ORM:

    * title,
    * description,
    * editor_ontology,
    * ontology_hash,
    * datasets::
    ```
        [
           {
                dataset_hash (uid),
                title,
                description,
                dataset_type (internal vs. AWS/GCP/Azure),
           },
           ...
        ],
    ```
    * label_rows::
    ```
        [
            {
                label_hash (uid),
                data_hash (uid),
                dataset_hash (uid),
                dataset_title,
                data_title,
                data_type,
                label_status
            },
            ...
        ]
    ```
    * annotation_task_status

    """

    DB_FIELDS = OrderedDict(
        [
            ("project_hash", str),
            ("title", str),
            ("description", str),
            ("created_at", datetime.datetime),
            ("last_edited_at", datetime.datetime),
            ("editor_ontology", (dict, str)),
            ("datasets", (list, str)),
            ("label_rows", (list, str)),
            ("ontology_hash", str),
            ("source_projects", list),
            ("workflow_manager_uuid", str),
        ]
    )

    NON_UPDATABLE_FIELDS = {"editor_ontology", "datasets", "label_rows"}

    def get_labels_list(self) -> List[Optional[str]]:
        """Returns a list of all optional label row IDs (label_hash uid) in a project. If no `label_hash` is found,
        a `None` value is appended. This can be useful for working with fetching additional label row data via
        :meth:`encord.project.Project.get_label_rows` for example.

        ```

                project = client_instance.get_project(<project_hash>)
                project_orm = project.get_project()

                labels_list = project_orm.get_labels_list()
                created_labels_list = []
                for label in labels_list:
                    if label is not None:  # None values will fail the operation
                        created_labels_list.append(label)

                label_rows = project.get_label_rows(created_labels_list, get_signed_url=False)
        ```
        """
        labels = self.label_rows() or []
        return [label.get("label_hash") for label in labels]

    @property
    def project_hash(self) -> str:
        return self["project_hash"]

    @property
    def title(self) -> str:
        return self["title"]

    @property
    def description(self) -> str:
        return self["description"]

    @property
    def editor_ontology(self):
        return self["editor_ontology"]

    @property
    def datasets(self):
        return self["datasets"]

    @property
    def label_rows(self):
        return self["label_rows"]

    @property
    def ontology_hash(self) -> str:
        return self["ontology_hash"]

    @property
    def source_projects(self):
        return self["source_projects"]

    @property
    def created_at(self) -> datetime.datetime:
        return self["created_at"]

    @property
    def last_edited_at(self) -> datetime.datetime:
        return self["last_edited_at"]

    @property
    def workflow_manager_uuid(self) -> UUID:
        """Accessing this property will raise a `WrongProjectTypeError` if the project is not a workflow project."""
        try:
            return self["workflow_manager_uuid"]
        except KeyError as e:
            raise WrongProjectTypeError(
                "This project is not a workflow project, workflow_manager_uuid is not available."
            ) from e


class ProjectCopy:
    pass


class ProjectUsers:
    pass


class ProjectDataset(BaseDTO):
    """Minimal information about a dataset attached to a project.

    Args:
        dataset_hash: UUID of the dataset attached to the project.
        title: Human-readable title of the dataset.
        description: Description of the dataset.
    """

    dataset_hash: UUID
    title: str
    description: str

    @classmethod
    def from_list(cls, dataset_list: List[Dict[str, Any]]) -> List[ProjectDataset]:
        return [cls.from_dict(i) for i in dataset_list]


class ProjectType(str, Enum):
    """Type of Project.

    **Values**:

    - **WORKFLOW:** Standard workflow Project with stages such as ANNOTATE and REVIEW.
    - **MANUAL_QA:** Project configured for manual QA only.
    """

    WORKFLOW = "workflow"
    MANUAL_QA = "manual_qa"


class ProjectStatus(str, Enum):
    """Lifecycle status of a Project.

    **Values**:

    - **NOT_STARTED:** The project has been created but no work has begun.
    - **IN_PROGRESS:** The project is active and annotation/review work is ongoing.
    - **IN_REVIEW:** The project is under review before completion.
    - **PAUSED:** The project is temporarily paused.
    - **COMPLETED:** All work on the project has been completed.
    - **CANCELLED:** The project has been canceled before completion.
    - **ARCHIVED:** The project is archived and no further work is expected.
    - **UNKNOWN:** An unrecognized status from a newer API version. Please update your SDK.
    """

    NOT_STARTED = "notStarted"
    IN_PROGRESS = "inProgress"
    IN_REVIEW = "inReview"
    PAUSED = "paused"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    ARCHIVED = "archived"

    UNKNOWN = "_unknown_"
    """
    This value will be returned if the Encord platform has a new project status that your SDK
    version does not recognize yet. Please update your SDK to the latest version.
    """

    @classmethod
    def _missing_(cls, value: Any) -> "ProjectStatus":
        """Return UNKNOWN for any unrecognized project status values."""
        return cls.UNKNOWN


class ProjectCopyOptions(str, Enum):
    """Options controlling what is copied when duplicating a project.

    **Values:**

    - **COLLABORATORS:** Copy project collaborators to the new project.
    - **DATASETS:** Copy or attach datasets to the new project.
    - **MODELS:** Copy model configuration and attachments.
    - **LABELS:** Copy labels associated with the project.
    """

    COLLABORATORS = "collaborators"
    DATASETS = "datasets"
    MODELS = "models"
    LABELS = "labels"


class ReviewApprovalState(str, Enum):
    """Approval state of a label in review.

    **Values**:

    - **APPROVED:** Label has been reviewed and approved.
    - **PENDING:** Label is pending review or decision.
    - **REJECTED:** Label has been reviewed and rejected.
    - **DELETED:** Label has been removed.
    - **NOT_SELECTED_FOR_REVIEW:** Label was not selected for review.
    """

    APPROVED = "APPROVED"
    PENDING = "PENDING"
    REJECTED = "REJECTED"
    DELETED = "DELETED"
    NOT_SELECTED_FOR_REVIEW = "NOT_SELECTED_FOR_REVIEW"


class CopyDatasetAction(str, Enum):
    """Strategy for handling datasets when copying a project.

    **Values**:

    - **ATTACH:** Attach the existing datasets from the original project to the
        copied project.
    - **CLONE:** Clone data units into a new dataset and attach that dataset to
        the copied project.
    """

    ATTACH = "ATTACH"
    CLONE = "CLONE"


@dataclass
class CopyDatasetOptions:
    """Options for copying the datasets associated with a project."""

    action: CopyDatasetAction = CopyDatasetAction.ATTACH
    """
    One of `CopyDatasetAction.ATTACH` or `CopyDatasetAction.CLONE`. (defaults to ATTACH)
    """
    dataset_title: Optional[str] = None
    dataset_description: Optional[str] = None
    datasets_to_data_hashes_map: Dict[str, List[str]] = field(default_factory=dict)
    """ A dictionary of `{ <dataset_hash>: List[<data_unit_hash>]}`.
    When provided with a CLONE action this will filter the copied data units.
    When combined with `CopyLabelsOptions`, only labels from specific data units will be copied.
    """


@dataclass
class CopyLabelsOptions:
    """Options for copying the labels associated with a project."""

    accepted_label_hashes: Optional[List[str]] = None
    """ A list of label hashes that will be copied to the new project  """
    accepted_label_statuses: Optional[List[ReviewApprovalState]] = None
    """ A list of label statuses to filter the labels copied to the new project, defined in `ReviewApprovalState`"""


@dataclass
class CopyProjectPayload:
    """WARN: do not use, this is only for internal purpose."""

    @dataclass
    class _CopyLabelsOptions:
        datasets_to_data_hashes_map: Dict[str, List[str]] = field(default_factory=dict)
        accepted_label_hashes: Optional[List[str]] = None
        accepted_label_statuses: Optional[List[ReviewApprovalState]] = None
        create_new_dataset: Optional[bool] = None

    @dataclass
    class _ProjectCopyMetadata:
        project_title: Optional[str] = None
        project_description: Optional[str] = None
        dataset_title: Optional[str] = None
        dataset_description: Optional[str] = None

    copy_project_options: List[ProjectCopyOptions] = field(default_factory=list)
    copy_labels_options: Optional[_CopyLabelsOptions] = None
    project_copy_metadata: Optional[_ProjectCopyMetadata] = None


class ProjectWorkflowType(Enum):
    """Workflow type for a project.

    **Values**:

    - **MANUAL_QA:** Manual QA workflow, where reviews are performed explicitly.
    - **BENCHMARK_QA:** Benchmark QA workflow, where annotators are presented with
        benchmark or honeypot data.
    """

    MANUAL_QA = "manual"
    BENCHMARK_QA = "benchmark"


class ManualReviewWorkflowSettings:
    """Sets the project QA workflow to "manual reviews". There are currently no available settings for this workflow"""

    pass


@dataclass
class BenchmarkQaWorkflowSettings:
    """Sets the project QA workflow to "Automatic", with benchmark data being presented to all the annotators"""

    source_projects: List[str] = field(default_factory=list)
    """
    For Benchmark QA projects, a list of project ids (project_hash-es)
        that contain the benchmark source data
    """


class ProjectSettings(BaseModel):
    """Project settings to apply when creating a project."""

    model_config = ConfigDict(extra="forbid")

    hide_annotator_usernames: Optional[bool] = None
    """
    Anonymize annotator identities during consensus review. If unset, annotator usernames are shown.
    """


ProjectWorkflowSettings = Union[ManualReviewWorkflowSettings, BenchmarkQaWorkflowSettings]
"""
A variant type that allows you to select the type of quality assurance workflow for the project,
and configure it.

Currently one of:
    :class:`ManualReviewWorkflowSettings`: a workflow with optional manual reviews
    :class:`BenchmarkQaWorkflowSettings`: annotators are presented with "benchmark" or "honeypot" data
"""


class ReviewMode(str, Enum):
    """**Values**:

    - **UNLABELLED:** The labels are added to the images. However, the one person must still go over
            all of the labels before submitting them for review.
    - **LABELLED:** The labels are added to the images and are marked as labelled. A reviewer will
            still need to approve those.
    - **REVIEWED:** The labels are added to the images and considered reviewed. No more action is
            required from the labeler or reviewer.
    """

    UNLABELLED = "unlabelled"
    LABELLED = "labelled"
    REVIEWED = "reviewed"


class CvatExportType(str, Enum):
    """Type of CVAT export to generate.

    **Values**:

    - **PROJECT:** Export annotations at the project level.
    - **TASK:** Export annotations at the task level.
    """

    PROJECT = "project"
    TASK = "task"


class TaskPriorityParams(BaseDTO):
    """Parameters for updating task priorities in bulk.

    Args:
        priorities: List of ``(task_hash, priority)`` tuples where ``task_hash``
            identifies the task and ``priority`` is a floating-point
            priority value to assign.
    """

    priorities: List[Tuple[str, float]]


class OrganisationTag(BaseDTO):
    """A tag defined at the organization level. It can be attached to projects or to storage folders.

    Args:
        uuid: Unique identifier of the tag.
        name: Human-readable name of the tag. Unique within the organization.
    """

    uuid: UUID
    name: str


ProjectTag = OrganisationTag
"""Deprecated since 0.1.205: use :class:`OrganisationTag`. Kept as an alias so existing imports and
``isinstance`` checks keep working."""


class CreateOrganisationTagPayload(BaseDTO):
    """Payload for creating an organization tag.

    Args:
        name: Human-readable name of the tag. Must be unique within the organization.
        description: Optional free-text description of the tag.
    """

    name: str
    description: Optional[str] = None


class AddProjectIssueTagsPayload(BaseDTO):
    """Payload for linking issue tags to a Project by name.

    Args:
        issue_tag_names: List of issue tag names to link to a Project.
    """

    issue_tag_names: List[str]


class _CreateProjectV3Payload(BaseDTO):
    title: str
    description: str
    dataset_ids: Optional[List[UUID]]
    ontology_id: Optional[UUID]


class _CreateProjectV3Result(BaseDTO):
    project_id: UUID


class ProjectDTO(BaseDTO):
    """Data transfer object representing a project.

    Args:
        project_hash: UUID of the project.
        project_type: Type of the project (workflow, manual QA, etc.).
        status: Current lifecycle status of the project.
        title: Human-readable title of the project.
        description: Description of the project.
        created_at: Timestamp when the project was created.
        last_edited_at: Timestamp when the project was last modified.
        ontology_hash: Identifier of the ontology associated with the project.
        editor_ontology: Full ontology definition used by the project editor.
        user_role: Role of the current user on this project, if known.
        source_projects: Optional list of project identifiers that this project was
            derived from (for example, benchmark sources).
        workflow_manager_uuid: UUID of the workflow manager associated with this project,
            if the project uses the workflow system.
        workflow: Workflow definition for the project, if available.
        workflow_v3: Workflow graph exposed through the workflow_v3 interface, if available.
    """

    project_hash: UUID
    project_type: ProjectType
    status: ProjectStatus
    title: str
    description: str
    created_at: datetime.datetime
    creator_email: str
    last_edited_at: datetime.datetime
    ontology_hash: str
    editor_ontology: Dict[str, Any]
    user_role: Optional[ProjectUserRole] = None
    source_projects: Optional[List[str]] = None
    workflow_manager_uuid: Optional[UUID] = None
    workflow: Optional[WorkflowDTO] = None
    workflow_v3: Optional[WorkflowV3DTO] = None


class CvatReviewMode(CamelStrEnum):
    """**Values**:

    - **UNLABELLED:** The labels are added to the images. However, the one person must still go over
            all the labels before submitting them for review.
    - **LABELLED:** The labels are added to the images and are marked as labelled. A reviewer will
            still need to approve those.
    - **REVIEWED:** The labels are added to the images and considered reviewed. No more action is
            required from the labeler or reviewer.
    """

    UNLABELLED = auto()
    LABELLED = auto()
    REVIEWED = auto()


class CvatImportDataItem(BaseDTO):
    """Single data item entry in a CVAT import.

    Args:
        data_path: Path to the data item in the original CVAT export.
        data_link: URL or storage link to the data item accessible by Encord.
        title: Human-readable title to use for the imported data item.
    """

    data_path: str
    data_link: str
    title: str


class CvatImportStartPayload(BaseDTO):
    """Payload for starting a CVAT import operation.

    Args:
        annotations_base64: Base64-encoded CVAT annotations file contents.
        dataset_uuid: UUID of the target dataset to import annotations into.
        review_mode: Review mode to apply to imported annotations.
        data: List of data items to be imported from the CVAT export.
        transform_bounding_boxes_to_polygons: If ``True``, convert CVAT bounding boxes to polygons on import.
    """

    annotations_base64: str
    dataset_uuid: UUID
    review_mode: CvatReviewMode
    data: List[CvatImportDataItem]
    transform_bounding_boxes_to_polygons: bool


class CvatImportGetResultParams(BaseDTO):
    """Parameters for polling the result of a CVAT import operation.

    Args:
        timeout_seconds: Maximum number of seconds to wait for the import to complete
            before returning the current status.
    """

    timeout_seconds: int


class CvatImportGetResultLongPollingStatus(str, Enum):
    """Status of a long-polling request for a CVAT import operation.

    **Values**:

    - **DONE:** The import has completed successfully.
    - **ERROR:** The import has failed. See the issues field in the response.
    - **PENDING:** The import is still in progress.
    """

    DONE = "DONE"
    ERROR = "ERROR"
    PENDING = "PENDING"


class CvatImportGetResultResponse(BaseDTO):
    """Response model for CVAT import operation status.

    Args:
        status (CvatImportGetResultLongPollingStatus): Import status ("DONE", "ERROR", "PENDING")
        project_uuid (Optional[UUID]): Created project ID. Only present when status="DONE"
        issues (Optional[Dict]): Import issues. Present for "DONE" (warnings) or "ERROR" (failures)
    """

    status: CvatImportGetResultLongPollingStatus
    project_uuid: Optional[UUID] = None
    issues: Optional[Dict] = None


class ProjectFilterParams(BaseDTO):
    """Filter parameters for the /v2/public/projects endpoint"""

    title_eq: Optional[str] = None
    title_like: Optional[str] = None
    desc_eq: Optional[str] = None
    desc_like: Optional[str] = None
    created_before: Optional[Union[str, datetime.datetime]] = None
    created_after: Optional[Union[str, datetime.datetime]] = None
    edited_before: Optional[Union[str, datetime.datetime]] = None
    edited_after: Optional[Union[str, datetime.datetime]] = None
    include_org_access: bool = False
    tags_anyof: Optional[List[str]] = None
    page_token: Optional[str] = None


class SetProjectStatusPayload(BaseDTO):
    """Payload for updating the status of a project.

    Args:
        status:New status to set for the project.
    """

    status: ProjectStatus


class GetProjectUsersPayload(BaseDTO):
    """Parameters for listing users on a project.

    Args:
        page_token: Optional token for fetching the next page of users from a
            previous call.
    """

    page_token: Optional[str] = None


class RemoveProjectUsersPayload(BaseDTO):
    """Payload for removing users from a project by email.

    Args:
        user_emails: Email addresses of the users to remove.
    """

    user_emails: List[str]


class ProjectUserResponse(BaseDTO):
    """
    This one should be merged with ProjectUser class
    But at the moment server doesn't return "project_hash" field (which is correct I suppose), that ProjectUser expects
    TODO: deprecate project_hash field from ProjectUsers and merge this two together
    """

    user_email: str
    user_role: ProjectUserRole


class ProjectBranchResult(BaseDTO):
    """A single branch entry returned by the list branches endpoint."""

    name: str


class ListBranchesParams(BaseDTO):
    """Query parameters for the list branches endpoint."""

    limit: Optional[int] = None
    page_token: Optional[str] = None


# --- Bulk classifications endpoint DTOs ---


class BulkClassificationsPayload(BaseDTO):
    """Request payload for ``POST /projects/{uuid}/label-rows/classifications``."""

    label_uuids: List[str]
    branch_name: str = "main"


class ClassificationAnswerObject(BaseDTO):
    """Nested answer within a :class:`ClassificationAnswerEntry`."""

    name: str
    value: str
    answers: Any  # list[AnswersAnswer] | str | float
    feature_hash: str
    manual_annotation: bool


class ClassificationAnswerEntry(BaseDTO):
    """Single classification answer returned by the bulk classifications endpoint.

    Matches the ``ClassificationAnswer`` shape produced by the legacy
    ``initialise_labels`` SDK path.
    """

    classification_hash: str
    feature_hash: Optional[str] = None
    classifications: List[ClassificationAnswerObject]
    range: Optional[List[Tuple[int, int]]] = None
    created_at: Optional[str] = None
    created_by: Optional[str] = None
    last_edited_at: Optional[str] = None
    last_edited_by: Optional[str] = None
    manual_annotation: Optional[bool] = None


class LabelClassificationsEntry(BaseDTO):
    """One label row's classification data in the bulk response."""

    label_uuid: UUID
    data_uuid: UUID
    data_title: Optional[str] = None
    branch_name: str = "main"
    classification_answers: Dict[str, ClassificationAnswerEntry] = {}
    export_uuid: Optional[UUID] = None
    exported_at: Optional[datetime.datetime] = None


class BulkClassificationsResponse(BaseDTO):
    """Response from ``POST /projects/{uuid}/label-rows/classifications``."""

    labels: List[LabelClassificationsEntry]
