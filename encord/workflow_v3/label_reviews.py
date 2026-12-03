"""Snapshots and actions for individual label reviews."""

from dataclasses import dataclass, field
from typing import Optional, Sequence, Union
from uuid import UUID

from encord.objects.frames import Range
from encord.orm.label_reviews_v3 import LabelReviewDecision
from encord.workflow_v3._client import WorkflowClient


@dataclass(frozen=True)
class LabelReviewsResult:
    """The outcome of applying one or more label review decisions."""

    task_submitted: bool
    """Whether this request triggered automatic task submission."""


@dataclass(frozen=True)
class WholeInstance:
    """Anchor a rejection to the entire label instance."""


@dataclass(frozen=True)
class FrameRanges:
    """Anchor a rejection to one or more inclusive frame ranges."""

    frame_ranges: Sequence[Range]


RejectionLocation = Union[WholeInstance, FrameRanges]


@dataclass(frozen=True)
class LabelReview:
    """A snapshot of one label review and its recorded decision."""

    _client: WorkflowClient = field(repr=False, compare=False)
    id: UUID
    task_id: UUID
    annotation_id: Optional[str]
    """Object or classification hash. Missing-feature reviews have no annotation ID."""

    decision: LabelReviewDecision

    def approve(self) -> LabelReviewsResult:
        """Approve this review."""
        from encord.workflow_v3._label_review_actions import decide_label_reviews

        return decide_label_reviews(self._client, self.task_id, [ApproveLabelReview(self)])

    def reject(
        self,
        *,
        location: Optional[RejectionLocation] = WholeInstance(),
        comment: Optional[str] = None,
        issue_tag_ids: Optional[Sequence[UUID]] = None,
    ) -> LabelReviewsResult:
        """Reject this review, optionally adding feedback.

        New threads cover the whole label by default. Use FrameRanges to scope a
        new thread or pass location=None to reopen an existing thread without feedback.
        """
        from encord.workflow_v3._label_review_actions import decide_label_reviews

        return decide_label_reviews(
            self._client, self.task_id, [RejectLabelReview(self, location, comment, issue_tag_ids)]
        )

    def reset_to_pending(self) -> LabelReviewsResult:
        """Reset the decision to pending, leaving the linked issue thread as it is."""
        from encord.workflow_v3._label_review_actions import decide_label_reviews

        return decide_label_reviews(self._client, self.task_id, [ResetLabelReviewToPending(self)])

    def mark_missing(
        self,
        *,
        comment: Optional[str] = None,
        issue_tag_ids: Optional[Sequence[UUID]] = None,
    ) -> LabelReviewsResult:
        """Mark an existing missing-label report as missing again and reopen its issue thread."""
        from encord.workflow_v3._label_review_actions import decide_label_reviews

        return decide_label_reviews(
            self._client, self.task_id, [MarkLabelReviewMissing(self, comment=comment, issue_tag_ids=issue_tag_ids)]
        )


@dataclass(frozen=True)
class ApproveLabelReview:
    """Approve a review in a batch."""

    review: LabelReview


@dataclass(frozen=True)
class RejectLabelReview:
    """Reject a review in a batch. New threads cover the whole label by default."""

    review: LabelReview
    location: Optional[RejectionLocation] = WholeInstance()
    comment: Optional[str] = None
    issue_tag_ids: Optional[Sequence[UUID]] = None


@dataclass(frozen=True)
class MarkLabelReviewMissing:
    """Mark an existing missing-label report as missing again in a batch."""

    review: LabelReview
    comment: Optional[str] = None
    issue_tag_ids: Optional[Sequence[UUID]] = None


@dataclass(frozen=True)
class ResetLabelReviewToPending:
    """Reset a review to pending in a batch."""

    review: LabelReview


LabelReviewAction = Union[ApproveLabelReview, RejectLabelReview, MarkLabelReviewMissing, ResetLabelReviewToPending]
