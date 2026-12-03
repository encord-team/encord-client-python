"""Wire models for workflow label reviews."""

from typing import List, Literal, Optional, Union
from uuid import UUID

from encord.orm.base_dto import BaseDTO
from encord.orm.workflow_v3 import ReadEnum


class LabelReviewDecision(ReadEnum):
    """The recorded decision for an individual label review."""

    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    MISSING = "missing"
    UNKNOWN = "_UNKNOWN_"


class LabelReviewDTO(BaseDTO):
    id: UUID
    task_id: UUID
    annotation_id: Optional[str] = None
    decision: LabelReviewDecision


class LabelReviewsResponseDTO(BaseDTO):
    results: List[LabelReviewDTO]


class WholeInstanceDTO(BaseDTO):
    type: Literal["whole_instance"] = "whole_instance"


class FrameRangeDTO(BaseDTO):
    start: int
    end: int


class FrameRangesDTO(BaseDTO):
    type: Literal["frames"] = "frames"
    frame_ranges: List[FrameRangeDTO]


class RejectionThreadDTO(BaseDTO):
    location: Union[WholeInstanceDTO, FrameRangesDTO]
    comment: Optional[str] = None
    issue_tag_ids: Optional[List[UUID]] = None


class ApproveDTO(BaseDTO):
    decision: Literal["approved"] = "approved"


class RejectDTO(BaseDTO):
    decision: Literal["rejected"] = "rejected"
    thread: Optional[RejectionThreadDTO] = None


class MarkMissingDTO(BaseDTO):
    decision: Literal["missing"] = "missing"
    comment: Optional[str] = None
    issue_tag_ids: Optional[List[UUID]] = None


class ResetToPendingDTO(BaseDTO):
    decision: Literal["pending"] = "pending"


DecisionTargetDTO = Union[ApproveDTO, RejectDTO, MarkMissingDTO, ResetToPendingDTO]


class LabelReviewDecisionDTO(BaseDTO):
    label_review_id: UUID
    from_decision: LabelReviewDecision
    to: DecisionTargetDTO


class DecideLabelReviewsPayload(BaseDTO):
    decisions: List[LabelReviewDecisionDTO]


class LabelReviewsResultDTO(BaseDTO):
    task_submitted: bool
