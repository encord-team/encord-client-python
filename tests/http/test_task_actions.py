import json
from dataclasses import replace
from datetime import datetime, timezone
from uuid import UUID

import pytest

from encord.configs import BearerConfig
from encord.exceptions import (
    AuthorisationError,
    InvalidArgumentsError,
    RateLimitExceededError,
    ServiceUnavailableError,
    UnknownException,
)
from encord.http.constants import RequestsSettings
from encord.http.v2.api_client import ApiClient
from encord.objects.frames import Range
from encord.orm.workflow_v3 import WorkflowV3DTO
from encord.workflow_v3 import (
    AnnotationStage,
    AnnotationTask,
    ApproveLabelReview,
    Assignment,
    DatasetTarget,
    ExternalStage,
    ExternalTask,
    FrameRanges,
    LabelReview,
    LabelReviewDecision,
    LabelReviewsResult,
    MarkLabelReviewMissing,
    RejectLabelReview,
    ResetLabelReviewToPending,
    ReviewStage,
    ReviewTask,
    SkipTask,
    StageType,
    StaleTaskError,
    Task,
    TaskStatus,
    Workflow,
)
from encord.workflow_v3._client import WorkflowClient
from encord.workflow_v3.settings import AnnotationStageSettingsV1, ExternalStageSettingsV1, ReviewStageSettingsV1
from tests.http.conftest import MockResponse


@pytest.mark.parametrize(
    "status_code,error_type",
    [
        (429, RateLimitExceededError),
        (500, UnknownException),
        (502, ServiceUnavailableError),
        (503, ServiceUnavailableError),
        (504, ServiceUnavailableError),
    ],
)
@pytest.mark.parametrize(
    "operation",
    [
        "external_submit",
        "assign",
        "release",
        "submit",
        "submit_bulk",
        "annotation_bulk",
        "review",
        "review_bulk",
        "label_review",
        "release_bulk",
    ],
)
def test_task_actions_never_replay_a_sent_mutation_on_retryable_http_errors(
    queued_response_server, status_code, error_type, operation
) -> None:
    server = queued_response_server(MockResponse(status_code=status_code), MockResponse(status_code=204))
    api = ApiClient(
        BearerConfig(
            "test-token", domain=server.domain, requests_settings=RequestsSettings(max_retries=3, backoff_factor=0)
        )
    )
    client = WorkflowClient(api, UUID(int=1))
    now = datetime.now(timezone.utc)
    task = ExternalTask(
        _client=client,
        id=UUID(int=2),
        stage_id=UUID(int=3),
        stage_type=StageType.EXTERNAL,
        target=DatasetTarget(client, UUID(int=4), client.project_id, "dataset", now, None),
        status=TaskStatus.ENTERED,
        priority=0.5,
        created_at=now,
        entered_at=now,
        processing_at=None,
        done_at=None,
        canceled_at=None,
        assignment=None,
    )

    with pytest.raises(error_type):
        if operation == "label_review":
            LabelReview(client, UUID(int=5), task.id, "box", LabelReviewDecision.PENDING).approve()
        elif operation == "external_submit":
            task.submit()
        elif operation == "submit_bulk":
            stage = ExternalStage(client, task.stage_id, "External", ExternalStageSettingsV1(), ())
            stage.submit_tasks([task])
        elif operation == "annotation_bulk":
            stage = AnnotationStage(client, task.stage_id, "Annotate", AnnotationStageSettingsV1(), ())
            manual = AnnotationTask(**{**vars(task), "stage_type": StageType.ANNOTATION})
            stage.submit_tasks([manual])
        elif operation in ("review", "review_bulk"):
            manual = ReviewTask(**{**vars(task), "stage_type": StageType.REVIEW})
            if operation == "review":
                manual.submit()
            else:
                stage = ReviewStage(client, task.stage_id, "Review", ReviewStageSettingsV1(), ())
                stage.submit_tasks([manual])
        elif operation == "release_bulk":
            from encord.workflow_v3._assignment_actions import release_tasks

            release_tasks(client, [task.id])
        else:
            manual = AnnotationTask(**{**vars(task), "stage_type": StageType.ANNOTATION})
            if operation == "assign":
                manual.assign("alice@example.com")
            elif operation == "submit":
                manual.submit()
            else:
                manual.release()

    assert server.handled_methods == ["POST"]
    assert task.status is TaskStatus.ENTERED


@pytest.fixture
def manual_task():
    client = WorkflowClient(ApiClient(BearerConfig("token")), UUID(int=1))
    now = datetime(2026, 10, 29, 10, tzinfo=timezone.utc)
    return AnnotationTask(
        _client=client,
        id=UUID(int=2),
        stage_id=UUID(int=3),
        stage_type=StageType.ANNOTATION,
        target=DatasetTarget(client, UUID(int=4), client.project_id, "dataset", now, None),
        status=TaskStatus.ENTERED,
        priority=0.5,
        created_at=now,
        entered_at=now,
        processing_at=None,
        done_at=None,
        canceled_at=None,
        assignment=Assignment("holder", "manager", now),
    )


@pytest.fixture
def review_task(manual_task):
    return ReviewTask(**{**vars(manual_task), "stage_type": StageType.REVIEW})


def test_label_review_iteration_fetches_all_reviews_in_one_request(mock_http_client, review_task):
    first, second = UUID(int=9), UUID(int=10)
    first_row = {
        "id": str(first),
        "taskId": str(review_task.id),
        "annotationId": "box",
        "decision": "pending",
    }
    second_row = {**first_row, "id": str(second), "annotationId": None, "decision": "missing"}
    mock_http_client.respond_with(MockResponse(json_body={"results": [first_row, second_row]}))

    reviews = review_task.get_label_reviews()
    assert not mock_http_client.sent_requests

    assert next(reviews).id == first
    [missing] = list(reviews)

    assert (missing.id, missing.annotation_id, missing.decision) == (second, None, LabelReviewDecision.MISSING)
    [request] = mock_http_client.sent_requests
    assert request.method == "GET"
    assert request.url.endswith(f"/tasks/{review_task.id}/label-reviews")


def test_mixed_label_review_actions_send_one_request_and_preserve_snapshots(mock_http_client, review_task):
    mock_http_client.respond_with(MockResponse(json_body={"taskSubmitted": True}))
    first = LabelReview(review_task._client, UUID(int=9), review_task.id, "box", LabelReviewDecision.PENDING)
    second = replace(first, id=UUID(int=10), annotation_id="other-box")
    third = replace(first, id=UUID(int=11), decision=LabelReviewDecision.APPROVED)
    tag_id = UUID(int=12)

    result = review_task.decide_label_reviews(
        [
            ApproveLabelReview(first),
            RejectLabelReview(
                second,
                location=FrameRanges([Range(0, 2)]),
                comment="Box too loose",
                issue_tag_ids=[tag_id],
            ),
            ResetLabelReviewToPending(third),
        ]
    )

    [request] = mock_http_client.sent_requests
    assert request.method == "POST"
    assert request.url.endswith(f"/tasks/{review_task.id}/label-reviews/decide")
    assert json.loads(request.body) == {
        "decisions": [
            {"labelReviewId": str(first.id), "fromDecision": "pending", "to": {"decision": "approved"}},
            {
                "labelReviewId": str(second.id),
                "fromDecision": "pending",
                "to": {
                    "decision": "rejected",
                    "thread": {
                        "location": {"type": "frames", "frameRanges": [{"start": 0, "end": 2}]},
                        "comment": "Box too loose",
                        "issueTagIds": [str(tag_id)],
                    },
                },
            },
            {"labelReviewId": str(third.id), "fromDecision": "approved", "to": {"decision": "pending"}},
        ]
    }
    assert result == LabelReviewsResult(task_submitted=True)
    assert first.decision is LabelReviewDecision.PENDING
    assert second.decision is LabelReviewDecision.PENDING
    assert third.decision is LabelReviewDecision.APPROVED


@pytest.mark.parametrize(
    ("method", "arguments", "target"),
    [
        ("approve", {}, {"decision": "approved"}),
        ("reject", {}, {"decision": "rejected", "thread": {"location": {"type": "whole_instance"}}}),
        ("reject", {"location": None}, {"decision": "rejected"}),
        ("reset_to_pending", {}, {"decision": "pending"}),
    ],
)
def test_single_label_review_actions_send_one_entry_to_the_same_endpoint(
    mock_http_client, review_task, method, arguments, target
):
    mock_http_client.respond_with(MockResponse(json_body={"taskSubmitted": False}))
    review = LabelReview(review_task._client, UUID(int=9), review_task.id, "box", LabelReviewDecision.APPROVED)

    result = getattr(review, method)(**arguments)

    [request] = mock_http_client.sent_requests
    assert request.url.endswith(f"/tasks/{review_task.id}/label-reviews/decide")
    assert json.loads(request.body) == {
        "decisions": [
            {"labelReviewId": str(review.id), "fromDecision": "approved", "to": target},
        ]
    }
    assert result == LabelReviewsResult(task_submitted=False)


@pytest.mark.parametrize("bulk", [False, True])
def test_marking_an_existing_review_missing_sends_feedback_on_the_same_endpoint(mock_http_client, review_task, bulk):
    mock_http_client.respond_with(MockResponse(json_body={"taskSubmitted": False}))
    review = LabelReview(review_task._client, UUID(int=9), review_task.id, None, LabelReviewDecision.PENDING)
    tag_id = UUID(int=12)

    if bulk:
        result = review_task.decide_label_reviews(
            [MarkLabelReviewMissing(review, comment="Still missing", issue_tag_ids=[tag_id])]
        )
    else:
        result = review.mark_missing(comment="Still missing", issue_tag_ids=[tag_id])

    [request] = mock_http_client.sent_requests
    assert request.url.endswith(f"/tasks/{review_task.id}/label-reviews/decide")
    assert json.loads(request.body) == {
        "decisions": [
            {
                "labelReviewId": str(review.id),
                "fromDecision": "pending",
                "to": {"decision": "missing", "comment": "Still missing", "issueTagIds": [str(tag_id)]},
            }
        ]
    }
    assert result == LabelReviewsResult(task_submitted=False)


@pytest.mark.parametrize("message", ["Label review changed since it was loaded", "Task is no longer live"])
def test_label_review_conflicts_raise_stale_task_error_with_backend_message(mock_http_client, review_task, message):
    review = LabelReview(review_task._client, UUID(int=9), review_task.id, "box", LabelReviewDecision.PENDING)
    mock_http_client.respond_with(MockResponse(status_code=409, json_body={"message": message}))

    with pytest.raises(StaleTaskError, match=f"task {review_task.id}.*{message}"):
        review.approve()


@pytest.mark.parametrize("bulk", [False, True])
def test_label_review_reject_defaults_to_whole_instance_with_feedback(mock_http_client, review_task, bulk):
    mock_http_client.respond_with(MockResponse(json_body={"taskSubmitted": False}))
    review = LabelReview(review_task._client, UUID(int=9), review_task.id, "box", LabelReviewDecision.PENDING)
    tag_id = UUID(int=12)

    if bulk:
        review_task.decide_label_reviews([RejectLabelReview(review, comment="Wrong class", issue_tag_ids=[tag_id])])
    else:
        review.reject(comment="Wrong class", issue_tag_ids=[tag_id])

    [request] = mock_http_client.sent_requests
    [action] = json.loads(request.body)["decisions"]
    assert action["to"] == {
        "decision": "rejected",
        "thread": {"location": {"type": "whole_instance"}, "comment": "Wrong class", "issueTagIds": [str(tag_id)]},
    }


@pytest.mark.parametrize(
    ("invalid", "message"),
    [
        ("empty", "at least one label review decision"),
        ("wrong task", "belong to this task"),
        ("duplicate", "only once"),
        ("feedback when reopening", "Rejection feedback requires"),
    ],
)
def test_invalid_label_review_batches_fail_before_sending(mock_http_client, review_task, invalid, message):
    review = LabelReview(review_task._client, UUID(int=9), review_task.id, "box", LabelReviewDecision.PENDING)
    batches = {
        "empty": [],
        "wrong task": [ApproveLabelReview(replace(review, task_id=UUID(int=10)))],
        "duplicate": [ApproveLabelReview(review), ResetLabelReviewToPending(review)],
        "feedback when reopening": [RejectLabelReview(review, location=None, comment="Needs work")],
    }

    with pytest.raises(ValueError, match=message):
        review_task.decide_label_reviews(batches[invalid])

    assert not mock_http_client.sent_requests


def test_label_review_batch_size_is_enforced_by_the_backend_without_splitting_requests(mock_http_client, review_task):
    review = LabelReview(review_task._client, UUID(int=9), review_task.id, "box", LabelReviewDecision.PENDING)
    actions = [ApproveLabelReview(replace(review, id=UUID(int=index + 1))) for index in range(101)]
    mock_http_client.respond_with(MockResponse(status_code=422, json_body={"message": "Batch too large"}))

    with pytest.raises(InvalidArgumentsError, match="Batch too large"):
        review_task.decide_label_reviews(actions)

    [request] = mock_http_client.sent_requests
    assert [entry["labelReviewId"] for entry in json.loads(request.body)["decisions"]] == [
        str(action.review.id) for action in actions
    ]


@pytest.mark.parametrize("bulk", [False, True])
@pytest.mark.parametrize(
    ("arguments", "payload"),
    [
        ({}, {}),
        ({"pathway_id": UUID(int=8)}, {"pathway": {"id": "00000000-0000-0000-0000-000000000008"}}),
        ({"pathway_id": str(UUID(int=8))}, {"pathway": {"id": "00000000-0000-0000-0000-000000000008"}}),
        ({"pathway_name": "Approve", "comment": "Reviewed"}, {"pathway": {"name": "Approve"}, "comment": "Reviewed"}),
    ],
)
def test_review_submission_sends_exact_ids_and_preserves_snapshots(
    mock_http_client, review_task, bulk, arguments, payload
):
    mock_http_client.respond_with(MockResponse(status_code=204))
    before = vars(review_task).copy()
    stage = ReviewStage(review_task._client, review_task.stage_id, "Review", ReviewStageSettingsV1(), ())

    second = replace(review_task, id=UUID(int=9))
    result = stage.submit_tasks([review_task, second], **arguments) if bulk else review_task.submit(**arguments)

    [request] = mock_http_client.sent_requests
    assert request.method == "POST"
    if bulk:
        assert request.url.endswith(f"/stages/{stage.id}/tasks/submit")
        assert json.loads(request.body) == {
            "taskIds": ["00000000-0000-0000-0000-000000000002", "00000000-0000-0000-0000-000000000009"],
            **payload,
        }
    else:
        assert request.url.endswith(f"/tasks/{review_task.id}/submit")
        assert json.loads(request.body) == payload
    assert result is None
    assert vars(review_task) == before
    assert not hasattr(review_task, "approve")
    assert not hasattr(review_task, "reject")


@pytest.mark.parametrize("bulk", [False, True])
@pytest.mark.parametrize(
    ("status", "error_type"), [(400, InvalidArgumentsError), (403, AuthorisationError), (409, StaleTaskError)]
)
def test_review_submission_preserves_backend_errors(mock_http_client, review_task, bulk, status, error_type):
    mock_http_client.respond_with(MockResponse(status_code=status, json_body={"message": "Review refused"}))
    stage = ReviewStage(review_task._client, review_task.stage_id, "Review", ReviewStageSettingsV1(), ())

    with pytest.raises(error_type, match="Review refused"):
        if bulk:
            stage.submit_tasks([review_task])
        else:
            review_task.submit()

    assert len(mock_http_client.sent_requests) == 1


def test_review_stage_rejects_empty_batches_without_sending(mock_http_client, review_task):
    stage = ReviewStage(review_task._client, review_task.stage_id, "Review", ReviewStageSettingsV1(), ())

    with pytest.raises(ValueError, match="at least one task"):
        stage.submit_tasks([])

    assert mock_http_client.sent_requests == []


@pytest.mark.parametrize("assigned", [False, True])
def test_release_sends_no_snapshot_assignment_and_repeated_release_is_not_rejected_locally(
    mock_http_client, manual_task, assigned
):
    mock_http_client.respond_with(MockResponse(status_code=204))
    task = manual_task if assigned else replace(manual_task, assignment=None)

    task.release()
    task.release()

    assert len(mock_http_client.sent_requests) == 2
    for request in mock_http_client.sent_requests:
        assert request.body in (None, b"", "")
        assert request.method == "POST"
        assert request.url.endswith(f"/tasks/{task.id}/release")


@pytest.mark.parametrize(
    ("selector", "wire"),
    [
        ({}, {}),
        ({"pathway_id": UUID(int=8)}, {"pathway": {"id": "00000000-0000-0000-0000-000000000008"}}),
        ({"pathway_name": "Finish", "comment": "Ready"}, {"pathway": {"name": "Finish"}, "comment": "Ready"}),
    ],
)
def test_annotation_stage_submits_exact_visits_with_one_shared_selector_and_comment(
    mock_http_client, manual_task, selector, wire
):
    stage = AnnotationStage(manual_task._client, manual_task.stage_id, "Annotate", AnnotationStageSettingsV1(), ())
    second = replace(manual_task, id=UUID(int=9))
    mock_http_client.respond_with(MockResponse(status_code=204))

    result = stage.submit_tasks([manual_task, second], **selector)

    [request] = mock_http_client.sent_requests
    assert request.url.endswith(f"/stages/{stage.id}/tasks/submit")
    assert json.loads(request.body) == {
        "taskIds": ["00000000-0000-0000-0000-000000000002", "00000000-0000-0000-0000-000000000009"],
        **wire,
    }
    assert result is None
    assert manual_task.status is second.status is TaskStatus.ENTERED


def test_annotation_stage_rejects_empty_batches_without_sending(mock_http_client, manual_task):
    stage = AnnotationStage(manual_task._client, manual_task.stage_id, "Annotate", AnnotationStageSettingsV1(), ())

    with pytest.raises(ValueError, match="at least one task"):
        stage.submit_tasks([])

    assert mock_http_client.sent_requests == []


@pytest.mark.parametrize(
    ("status", "error_type"), [(400, InvalidArgumentsError), (403, AuthorisationError), (409, StaleTaskError)]
)
def test_annotation_stage_submission_preserves_backend_errors(mock_http_client, manual_task, status, error_type):
    stage = AnnotationStage(manual_task._client, manual_task.stage_id, "Annotate", AnnotationStageSettingsV1(), ())
    mock_http_client.respond_with(MockResponse(status_code=status, json_body={"message": "Batch refused"}))

    with pytest.raises(error_type, match="Batch refused"):
        stage.submit_tasks([manual_task])

    assert len(mock_http_client.sent_requests) == 1


@pytest.mark.parametrize("operation,args", [("assign", ("alice@example.com",)), ("release", ())])
def test_manual_action_conflicts_report_a_stale_visit(mock_http_client, manual_task, operation, args):
    mock_http_client.respond_with(MockResponse(status_code=409, json_body={"message": "Opaque conflict"}))

    with pytest.raises(StaleTaskError) as error:
        getattr(manual_task, operation)(*args)

    assert type(error.value) is StaleTaskError
    assert "Opaque conflict" in error.value.message
    assert len(mock_http_client.sent_requests) == 1


@pytest.mark.parametrize("operation,args", [("assign", ("alice@example.com",)), ("release", ())])
@pytest.mark.parametrize("status_code,error_type", [(400, InvalidArgumentsError), (403, AuthorisationError)])
def test_manual_actions_preserve_invalid_action_and_permission_errors(
    mock_http_client, manual_task, operation, args, status_code, error_type
):
    mock_http_client.respond_with(MockResponse(status_code=status_code, json_body={"message": "Cannot act"}))

    with pytest.raises(error_type):
        getattr(manual_task, operation)(*args)

    assert len(mock_http_client.sent_requests) == 1


def test_assignment_sends_the_required_email_without_extra_requests(mock_http_client, manual_task):
    mock_http_client.respond_with(MockResponse(status_code=204))

    result = manual_task.assign("alice@example.com")

    assert result is None
    [request] = mock_http_client.sent_requests
    assert request.method == "POST"
    assert request.url.endswith(f"/tasks/{manual_task.id}/assign")
    assert json.loads(request.body) == {"assignee": "alice@example.com"}


@pytest.mark.parametrize(
    ("selector", "payload"),
    [
        ({}, {}),
        ({"pathway_id": UUID(int=8)}, {"pathway": {"id": str(UUID(int=8))}}),
        ({"pathway_id": str(UUID(int=8))}, {"pathway": {"id": str(UUID(int=8))}}),
        ({"pathway_name": "Finish", "comment": "Ready"}, {"pathway": {"name": "Finish"}, "comment": "Ready"}),
    ],
)
def test_annotation_submission_sends_one_request_and_leaves_its_snapshot_unchanged(
    mock_http_client, manual_task, selector, payload
):
    mock_http_client.respond_with(MockResponse(status_code=204))
    before = vars(manual_task).copy()

    result = manual_task.submit(**selector)

    assert result is None
    assert vars(manual_task) == before
    [request] = mock_http_client.sent_requests
    assert request.method == "POST"
    assert request.url.endswith(f"/tasks/{manual_task.id}/submit")
    assert json.loads(request.body) == payload


@pytest.mark.parametrize(
    "selector",
    [
        {"pathway_id": UUID(int=8), "pathway_name": "Finish"},
        {"pathway_name": ""},
        {"pathway_name": "   "},
    ],
)
def test_submission_rejects_conflicting_or_blank_selectors_before_sending(mock_http_client, manual_task, selector):
    with pytest.raises(ValueError):
        manual_task.submit(**selector)

    assert mock_http_client.sent_requests == []


def test_submission_rejects_an_invalid_uuid_before_sending(mock_http_client, manual_task):
    with pytest.raises(ValueError):
        manual_task.submit(pathway_id="not-a-uuid")

    assert mock_http_client.sent_requests == []


@pytest.mark.parametrize(
    ("status", "error_type"),
    [
        (400, InvalidArgumentsError),
        (403, AuthorisationError),
        (409, StaleTaskError),
    ],
)
def test_annotation_submission_preserves_standard_errors_and_stale_visit_identity(
    mock_http_client, manual_task, status, error_type
):
    mock_http_client.respond_with(MockResponse(status_code=status, json_body={"message": "Backend refusal"}))

    with pytest.raises(error_type) as raised:
        manual_task.submit()

    assert "Backend refusal" in raised.value.message
    assert raised.value.context is not None
    assert len(mock_http_client.sent_requests) == 1
    if status == 409:
        assert str(manual_task.id) in raised.value.message
        assert str(manual_task._client.project_id) in raised.value.message


@pytest.mark.parametrize(
    "message",
    [
        "Pathway Rules Failed: COMMENT_REQUIRED: A comment is required.",
        "Pathway Rules Failed: NO_PENDING_LABEL_REVIEWS: Pending reviews. COMMENT_REQUIRED: Comment missing.",
    ],
)
def test_annotation_validation_failures_preserve_the_backend_message(mock_http_client, manual_task, message):
    mock_http_client.respond_with(MockResponse(status_code=400, json_body={"message": message}))

    with pytest.raises(InvalidArgumentsError) as raised:
        manual_task.submit()

    assert type(raised.value) is InvalidArgumentsError
    assert raised.value.message == message
    assert raised.value.context is not None


def test_only_annotation_review_and_external_tasks_expose_submission():
    assert hasattr(AnnotationTask, "submit")
    assert not hasattr(Task, "submit")
    assert hasattr(ReviewTask, "submit")
    assert hasattr(ExternalTask, "submit")
    assert not hasattr(SkipTask, "submit")


@pytest.mark.parametrize("count", [1, 1001])
def test_bulk_release_returns_none_and_sends_task_ids_without_changing_snapshots(mock_http_client, manual_task, count):
    workflow = Workflow(
        manual_task._client.api_client,
        manual_task._client.project_id,
        WorkflowV3DTO(id=UUID(int=8), stages=(), pathways=()),
    )
    mock_http_client.respond_with(MockResponse(status_code=204))
    assignment = manual_task.assignment
    tasks = [replace(manual_task, id=UUID(int=index + 1)) for index in range(count)]

    result = workflow.release_tasks(tasks)

    assert result is None
    assert manual_task.assignment == assignment
    [request] = mock_http_client.sent_requests
    assert request.method == "POST"
    assert request.url.endswith("/workflow-v3/tasks/release")
    assert json.loads(request.body) == {"taskIds": [str(task.id) for task in tasks]}


def test_bulk_release_rejects_empty_batches_without_sending(mock_http_client, manual_task):
    workflow = Workflow(
        manual_task._client.api_client,
        manual_task._client.project_id,
        WorkflowV3DTO(id=UUID(int=8), stages=(), pathways=()),
    )

    with pytest.raises(ValueError, match="at least one task"):
        workflow.release_tasks([])

    assert mock_http_client.sent_requests == []


@pytest.mark.parametrize(
    "task_class,stage_class,settings_class",
    [
        (AnnotationTask, AnnotationStage, AnnotationStageSettingsV1),
        (ReviewTask, ReviewStage, ReviewStageSettingsV1),
        (ExternalTask, ExternalStage, ExternalStageSettingsV1),
    ],
)
@pytest.mark.parametrize("status_code", [204, 422])
def test_submission_batch_size_is_enforced_by_the_backend_without_splitting_requests(
    mock_http_client, manual_task, task_class, stage_class, settings_class, status_code
):
    task = task_class(**{**vars(manual_task), "stage_type": stage_class.stage_type})
    tasks = [replace(task, id=UUID(int=index + 1)) for index in range(101)]
    stage = stage_class(task._client, task.stage_id, "Work", settings_class(), ())
    mock_http_client.respond_with(MockResponse(status_code=status_code, json_body={"message": "Batch too large"}))

    if status_code == 422:
        with pytest.raises(InvalidArgumentsError, match="Batch too large"):
            stage.submit_tasks(tasks)
    else:
        assert stage.submit_tasks(tasks) is None

    [request] = mock_http_client.sent_requests
    assert request.url.endswith(f"/stages/{stage.id}/tasks/submit")
    assert json.loads(request.body) == {"taskIds": [str(task.id) for task in tasks]}


@pytest.mark.parametrize(
    "status_code,error_type",
    [(409, StaleTaskError), (403, AuthorisationError), (400, InvalidArgumentsError), (422, InvalidArgumentsError)],
)
def test_bulk_release_preserves_permission_and_validation_errors_and_maps_stale_tasks(
    mock_http_client, manual_task, status_code, error_type
):
    workflow = Workflow(
        manual_task._client.api_client,
        manual_task._client.project_id,
        WorkflowV3DTO(id=UUID(int=8), stages=(), pathways=()),
    )
    mock_http_client.respond_with(MockResponse(status_code=status_code, json_body={"message": "Cannot release"}))

    with pytest.raises(error_type, match="Cannot release"):
        workflow.release_tasks([replace(manual_task, id=UUID(int=index + 1)) for index in range(1001)])

    assert len(mock_http_client.sent_requests) == 1
