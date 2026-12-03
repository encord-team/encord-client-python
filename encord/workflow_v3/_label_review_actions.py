"""Transport for workflow label-review reads and decisions."""

from typing import Iterator, Optional, Sequence, Union
from uuid import UUID

from encord.exceptions import ResourceExistsError
from encord.orm import label_reviews_v3 as dto
from encord.workflow_v3._client import WorkflowClient
from encord.workflow_v3.exceptions import StaleTaskError
from encord.workflow_v3.label_reviews import (
    ApproveLabelReview,
    FrameRanges,
    LabelReview,
    LabelReviewAction,
    LabelReviewsResult,
    MarkLabelReviewMissing,
    RejectLabelReview,
    ResetLabelReviewToPending,
    WholeInstance,
)


def list_label_reviews(client: WorkflowClient, task_id: UUID) -> Iterator[LabelReview]:
    response = client.api_client.get(
        f"projects/{client.project_id}/workflow-v3/tasks/{task_id}/label-reviews",
        params=None,
        result_type=dto.LabelReviewsResponseDTO,
    )
    for record in response.results:
        yield LabelReview(client, record.id, record.task_id, record.annotation_id, record.decision)


def _rejection_thread(action: RejectLabelReview) -> Optional[dto.RejectionThreadDTO]:
    location: Union[dto.WholeInstanceDTO, dto.FrameRangesDTO]
    if action.location is None:
        if action.comment is not None or action.issue_tag_ids is not None:
            raise ValueError("Rejection feedback requires WholeInstance or FrameRanges.")
        return None
    if isinstance(action.location, WholeInstance):
        location = dto.WholeInstanceDTO()
    elif isinstance(action.location, FrameRanges):
        location = dto.FrameRangesDTO(
            frame_ranges=[dto.FrameRangeDTO(start=item.start, end=item.end) for item in action.location.frame_ranges]
        )
    else:
        raise TypeError("Expected WholeInstance or FrameRanges.")
    return dto.RejectionThreadDTO(
        location=location,
        comment=action.comment,
        issue_tag_ids=list(action.issue_tag_ids) if action.issue_tag_ids is not None else None,
    )


def _decision_target(action: LabelReviewAction) -> dto.DecisionTargetDTO:
    if isinstance(action, ApproveLabelReview):
        return dto.ApproveDTO()
    if isinstance(action, RejectLabelReview):
        return dto.RejectDTO(thread=_rejection_thread(action))
    if isinstance(action, MarkLabelReviewMissing):
        return dto.MarkMissingDTO(
            comment=action.comment,
            issue_tag_ids=list(action.issue_tag_ids) if action.issue_tag_ids is not None else None,
        )
    if isinstance(action, ResetLabelReviewToPending):
        return dto.ResetToPendingDTO()
    raise TypeError("Expected a label review action.")


def decide_label_reviews(
    client: WorkflowClient, task_id: UUID, actions: Sequence[LabelReviewAction]
) -> LabelReviewsResult:
    if not actions:
        raise ValueError("Apply at least one label review decision.")

    decisions = []
    seen: set[UUID] = set()
    for action in actions:
        target = _decision_target(action)
        review = action.review
        if review.task_id != task_id or review._client.project_id != client.project_id:
            raise ValueError("Every label review must belong to this task.")
        if review.id in seen:
            raise ValueError("Each label review may appear only once.")
        if review.decision is dto.LabelReviewDecision.UNKNOWN:
            raise ValueError("Cannot act on an unrecognized label review decision.")
        seen.add(review.id)
        decisions.append(
            dto.LabelReviewDecisionDTO(label_review_id=review.id, from_decision=review.decision, to=target)
        )

    try:
        response = client.api_client.post(
            f"projects/{client.project_id}/workflow-v3/tasks/{task_id}/label-reviews/decide",
            params=None,
            payload=dto.DecideLabelReviewsPayload(decisions=decisions),
            result_type=dto.LabelReviewsResultDTO,
            allow_retries=False,
        )
    except ResourceExistsError as exc:
        raise StaleTaskError(
            f"Cannot decide label reviews for task {task_id} in project {client.project_id}: {exc.message}",
            context=exc.context,
        ) from exc
    return LabelReviewsResult(task_submitted=response.task_submitted)
