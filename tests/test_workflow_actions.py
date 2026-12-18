import json
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse
from uuid import UUID

import pytest
from requests import Response, Session

from encord import Project
from encord.client import EncordClientProject
from encord.exceptions import InvalidArgumentsError, LabelRowError, WrongProjectTypeError
from encord.http.querier import Querier, RequestContext
from encord.objects import LabelRowV2
from encord.orm.collection import ProjectCollection as OrmProjectCollection
from encord.orm.collection import (
    ProjectCollectionType,
    ProjectDataCollectionItemResponse,
    ProjectLabelCollectionItemResponse,
)
from encord.orm.label_row import AnnotationTaskStatus, LabelRow, LabelRowMetadata, LabelRowMetadataDTO, ShadowDataState
from encord.orm.storage import CustomerProvidedVideoMetadata
from encord.orm.workflow_v3 import WorkflowV3DTO
from encord.workflow_v3 import Workflow
from tests.test_data.label_rows_metadata_blurb import LABEL_ROW_BLURB, LABEL_ROW_METADATA_BLURB

_LEGACY_TASK_MEMBERS = {
    "label_status": lambda row: row.label_status,
    "annotation_task_status": lambda row: row.annotation_task_status,
    "priority": lambda row: row.priority,
    "workflow_reopen": lambda row: row.workflow_reopen(),
    "workflow_complete": lambda row: row.workflow_complete(),
    "set_priority": lambda row: row.set_priority(0.5),
}
_NATIVE_LABEL_METADATA = {
    **LABEL_ROW_METADATA_BLURB[0],
    "label_uuid": LABEL_ROW_METADATA_BLURB[0]["label_hash"],
    "data_uuid": LABEL_ROW_METADATA_BLURB[0]["data_hash"],
    "dataset_uuid": LABEL_ROW_METADATA_BLURB[0]["dataset_hash"],
    "annotation_task_status": None,
    "audio_sample_rate": None,
    "audio_codec": None,
    "audio_bit_depth": None,
    "audio_num_channels": None,
}
_METADATA_WITHOUT_LISTED_TASK = {**_NATIVE_LABEL_METADATA, "task_uuid": None}
_DETACHED_MEDIA = CustomerProvidedVideoMetadata(
    fps=25, duration=4, width=64, height=64, file_size=0, mime_type="video/mp4"
)


@pytest.fixture
def project_with_native_label_row(project: Project, monkeypatch: pytest.MonkeyPatch):
    project._workflow_v3 = Workflow(
        project._api_client, UUID(project.project_hash), WorkflowV3DTO(id=UUID(int=1), stages=(), pathways=())
    )
    task_id = UUID(int=2)
    stage_id = str(UUID(int=3))
    metadata = LabelRowMetadataDTO.from_dict(
        {
            **_NATIVE_LABEL_METADATA,
            "task_uuid": str(task_id),
            "workflow_graph_node": {"uuid": stage_id, "title": "Review"},
        }
    )
    monkeypatch.setattr(project._api_client, "get_paged_iterator", MagicMock(return_value=[metadata]))
    return project, task_id, stage_id


def test_native_label_row_keeps_the_listed_task_and_stage_when_loading_labels(project_with_native_label_row):
    project, task_id, stage_id = project_with_native_label_row
    [row] = project.list_label_rows_v2()

    with patch.object(project._client, "get_label_rows", return_value=[LabelRow(LABEL_ROW_BLURB[0])]):
        row.initialise_labels()

    assert row.task_uuid == task_id
    assert row.workflow_graph_node is not None
    assert row.workflow_graph_node.uuid == stage_id
    assert row.workflow_graph_node.title == "Review"


def test_attaching_a_label_row_to_a_native_project_rejects_legacy_task_members(project_with_native_label_row):
    project, _, _ = project_with_native_label_row
    row = LabelRowV2.from_media_metadata(project._ontology, _DETACHED_MEDIA)

    row.attach_to_project(project, LABEL_ROW_METADATA_BLURB[0]["data_hash"])

    with pytest.raises(WrongProjectTypeError, match="Workflow V3"):
        _ = row.priority


def test_native_label_row_without_workflow_metadata_has_no_task_or_stage(project_with_native_label_row):
    project, _, _ = project_with_native_label_row
    project._api_client.get_paged_iterator.return_value = [LabelRowMetadataDTO.from_dict(_METADATA_WITHOUT_LISTED_TASK)]

    [row] = project.list_label_rows_v2(include_workflow_graph_node=False)

    assert row.task_uuid is None
    assert row.workflow_graph_node is None


@pytest.mark.parametrize("task_is_listed", [True, False])
@pytest.mark.parametrize("member", sorted(_LEGACY_TASK_MEMBERS))
def test_native_label_row_rejects_legacy_task_members_whether_or_not_its_task_is_listed(
    project_with_native_label_row, member, task_is_listed
):
    project, _, _ = project_with_native_label_row
    if not task_is_listed:
        project._api_client.get_paged_iterator.return_value = [
            LabelRowMetadataDTO.from_dict(_METADATA_WITHOUT_LISTED_TASK)
        ]
    [row] = project.list_label_rows_v2()

    with pytest.raises(WrongProjectTypeError, match=f'"{member}" is not available for Workflow V3 projects'):
        _LEGACY_TASK_MEMBERS[member](row)


@pytest.mark.parametrize("task_is_listed", [True, False])
def test_native_label_row_has_no_user_emails_whether_or_not_its_task_is_listed(
    project_with_native_label_row, task_is_listed
):
    project, _, _ = project_with_native_label_row
    if not task_is_listed:
        project._api_client.get_paged_iterator.return_value = [
            LabelRowMetadataDTO.from_dict(_METADATA_WITHOUT_LISTED_TASK)
        ]

    [row] = project.list_label_rows_v2()

    assert row.assigned_user_email is None
    assert row.last_actioned_by_user_email is None


@pytest.mark.parametrize(
    ("collection_type", "item_type", "use_list_collections", "list_collection_items"),
    [
        (ProjectCollectionType.FRAME, ProjectDataCollectionItemResponse, False, "list_frames"),
        (ProjectCollectionType.LABEL, ProjectLabelCollectionItemResponse, True, "list_annotations"),
    ],
)
def test_native_collection_rows_reject_legacy_task_members(
    project_with_native_label_row, collection_type, item_type, use_list_collections, list_collection_items
):
    project, _, _ = project_with_native_label_row
    collection = OrmProjectCollection(
        collection_uuid=UUID(int=2),
        project_uuid=UUID(project.project_hash),
        name="Review sample",
        description=None,
        collection_type=collection_type,
    )
    item = item_type(
        label_row_metadata=LabelRowMetadataDTO.from_dict(_METADATA_WITHOUT_LISTED_TASK),
        instances=[],
    )
    project._api_client.get_paged_iterator.side_effect = [iter([collection]), iter([item])]

    if use_list_collections:
        [sdk_collection] = project.list_collections()
    else:
        sdk_collection = project.get_collection(collection.collection_uuid)
    [(row, _)] = getattr(sdk_collection, list_collection_items)()

    assert row.task_uuid is None
    for member in ("set_priority", "workflow_complete", "workflow_reopen"):
        with pytest.raises(WrongProjectTypeError, match=member):
            _LEGACY_TASK_MEMBERS[member](row)


def test_legacy_label_row_without_workflow_metadata_rejects_task_uuid_and_set_priority(project: Project):
    project._workflow = MagicMock()
    raw_metadata = {**LABEL_ROW_METADATA_BLURB[0], "workflow_graph_node": None, "annotation_task_status": "QUEUED"}
    with patch.object(project._client, "list_label_rows", return_value=[LabelRowMetadata.from_dict(raw_metadata)]):
        [row] = project.list_label_rows_v2(include_workflow_graph_node=False)

    assert row.annotation_task_status is AnnotationTaskStatus.QUEUED
    with pytest.raises(WrongProjectTypeError, match="task_uuid"):
        _ = row.task_uuid
    with pytest.raises(WrongProjectTypeError, match="Setting priority"):
        row.set_priority(0.5)


def test_native_label_listing_preserves_filters_and_metadata_flags_across_v2_pages(project: Project):
    project._workflow_v3 = Workflow(
        project._api_client, UUID(project.project_hash), WorkflowV3DTO(id=UUID(int=1), stages=(), pathways=())
    )
    data_uuids = [_NATIVE_LABEL_METADATA["data_uuid"], str(UUID(int=4))]
    client_metadata = {"source": "review"}
    responses = []
    for data_uuid, next_page_token in zip(data_uuids, ["next", None]):
        response = Response()
        response.status_code = 200
        response._content = json.dumps(
            {
                "results": [
                    {
                        **_METADATA_WITHOUT_LISTED_TASK,
                        "data_uuid": data_uuid,
                        "branch_name": "draft",
                        "client_metadata": client_metadata,
                    }
                ],
                "next_page_token": next_page_token,
            }
        ).encode()
        responses.append(response)

    with patch.object(Session, "send", side_effect=responses) as send:
        rows = project.list_label_rows_v2(
            data_hashes=data_uuids,
            branch_name="draft",
            data_title_eq="Image 1",
            data_title_like="Image %",
            edited_after=datetime(2026, 1, 1, tzinfo=timezone.utc),
            edited_before="2026-02-01T00:00:00Z",
            include_workflow_graph_node=False,
            include_client_metadata=True,
        )

    assert [(row.data_hash, row.branch_name) for row in rows] == [(data_uuid, "draft") for data_uuid in data_uuids]
    assert [row.client_metadata for row in rows] == [client_metadata, client_metadata]
    first, second = [urlparse(call.args[0].url) for call in send.call_args_list]
    assert first.path == f"/v2/public/projects/{project._client.project_hash}/label-rows"
    query = parse_qs(first.query)
    assert query["dataUuids"] == data_uuids
    assert query["labelBranch"] == ["draft"]
    assert query["dataTitleEq"] == ["Image 1"]
    assert query["dataTitleLike"] == ["Image %"]
    assert query["editedAfter"] == ["2026-01-01T00:00:00+00:00"]
    assert query["editedBefore"] == ["2026-02-01T00:00:00+00:00"]
    assert query["includeWorkflowGraphNode"] == ["False"]
    assert query["includeClientMetadata"] == ["True"]
    assert parse_qs(second.query) == {**query, "pageToken": ["next"]}


def test_native_label_listing_deduplicates_data_hashes_before_splitting_requests(project_with_native_label_row):
    project, _, _ = project_with_native_label_row
    get_pages = project._api_client.get_paged_iterator
    get_pages.return_value = []
    data_hashes = [str(UUID(int=i)) for i in range(1, 102)]

    project.list_label_rows_v2(data_hashes=[data_hashes[0], *data_hashes])

    assert [call.kwargs["params"].data_uuids for call in get_pages.call_args_list] == [
        data_hashes[:100],
        data_hashes[100:],
    ]


def test_native_label_listing_preserves_image_group_frame_metadata_when_requested(project_with_native_label_row):
    project, _, _ = project_with_native_label_row
    image_uuid = str(UUID(int=4))
    project._api_client.get_paged_iterator.return_value = [
        LabelRowMetadataDTO.from_dict(
            {
                **_NATIVE_LABEL_METADATA,
                "data_type": "IMG_GROUP",
                "images_data": [
                    {
                        "image_uuid": image_uuid,
                        "index": 0,
                        "title": "frame.png",
                        "width": 64,
                        "height": 64,
                        "file_type": "image/png",
                    }
                ],
            }
        )
    ]

    [with_frames] = project.list_label_rows_v2(include_images_data=True)
    [without_frames] = project.list_label_rows_v2()

    assert with_frames.get_frame_metadata(image_uuid).title == "frame.png"
    with pytest.raises(LabelRowError, match="Image data is not present"):
        without_frames.get_frame_metadata()


@pytest.mark.parametrize(
    ("option", "kwargs"),
    [
        ("label_hashes", {"label_hashes": [str(UUID(int=1))]}),
        ("shadow_data_state", {"shadow_data_state": ShadowDataState.SHADOW_DATA}),
        (r"workflow_graph_node_title_eq.*stage\.get_tasks\(\)", {"workflow_graph_node_title_eq": "Review"}),
        (r"workflow_graph_node_title_like.*stage\.get_tasks\(\)", {"workflow_graph_node_title_like": "Review%"}),
        ("include_children", {"include_children": True}),
        ("include_all_label_branches", {"include_all_label_branches": True}),
        (
            "resolve_client_metadata_locally",
            {"resolve_client_metadata_locally": True, "include_client_metadata": True},
        ),
    ],
)
def test_native_label_listing_rejects_unsupported_options_before_fetching_pages(
    project_with_native_label_row, option, kwargs
):
    project, _, _ = project_with_native_label_row

    with pytest.raises(InvalidArgumentsError, match=option):
        project.list_label_rows_v2(**kwargs)

    project._api_client.get_paged_iterator.assert_not_called()


def test_native_label_listing_rejects_legacy_status_filter(project_with_native_label_row):
    project, _, _ = project_with_native_label_row

    with pytest.raises(WrongProjectTypeError, match=r"Use project\.workflow_v3"):
        project.list_label_rows_v2(label_statuses=[AnnotationTaskStatus.QUEUED])

    project._api_client.get_paged_iterator.assert_not_called()


def test_native_label_listing_short_circuits_an_empty_data_filter(project_with_native_label_row):
    project, _, _ = project_with_native_label_row

    assert project.list_label_rows_v2(data_hashes=[]) == []

    project._api_client.get_paged_iterator.assert_not_called()


@patch.object(Querier, "_execute")
@patch.object(EncordClientProject, "list_label_rows")
def test_workflow_reopen(list_label_rows_mock: MagicMock, querier_request_mock: MagicMock, project: Project):
    label_rows_metadata = [LabelRowMetadata.from_dict(row) for row in LABEL_ROW_METADATA_BLURB]
    list_label_rows_mock.return_value = label_rows_metadata
    querier_request_mock.return_value = (True, RequestContext())

    test_label_row = project.list_label_rows_v2()[0]

    test_label_row.workflow_reopen()

    querier_request_mock.assert_called_once()

    request = querier_request_mock.call_args[0][0]
    request_data = json.loads(request.data)

    assert request_data["query_type"] == "labelworkflowgraphnode"
    assert request_data["values"]["payload"]["action"] == "reopen"
    assert request_data["values"]["uid"] == [test_label_row.label_hash]


@patch.object(Querier, "_execute")
@patch.object(EncordClientProject, "list_label_rows")
def test_workflow_reopen_bundle(list_label_rows_mock: MagicMock, querier_request_mock: MagicMock, project: Project):
    label_rows_metadata = [LabelRowMetadata.from_dict(row) for row in LABEL_ROW_METADATA_BLURB]
    list_label_rows_mock.return_value = label_rows_metadata
    querier_request_mock.return_value = (True, RequestContext())

    with project.create_bundle() as bundle:
        for lr in project.list_label_rows_v2():
            lr.workflow_reopen(bundle=bundle)

    querier_request_mock.assert_called_once()

    request = querier_request_mock.call_args[0][0]
    request_data = json.loads(request.data)

    assert request_data["query_type"] == "labelworkflowgraphnode"
    assert request_data["values"]["payload"]["action"] == "reopen"
    assert request_data["values"]["uid"] == [lr.label_hash for lr in label_rows_metadata]


@patch.object(Querier, "_execute")
@patch.object(EncordClientProject, "list_label_rows")
def test_workflow_complete(list_label_rows_mock: MagicMock, querier_request_mock: MagicMock, project: Project):
    label_rows_metadata = [LabelRowMetadata.from_dict(row) for row in LABEL_ROW_METADATA_BLURB]
    list_label_rows_mock.return_value = label_rows_metadata
    querier_request_mock.return_value = (True, RequestContext())

    test_label_row = project.list_label_rows_v2()[0]

    test_label_row.workflow_complete()

    querier_request_mock.assert_called_once()

    request = querier_request_mock.call_args[0][0]
    request_data = json.loads(request.data)

    assert request_data["query_type"] == "labelworkflowgraphnode"
    assert request_data["values"]["payload"]["action"] == "complete"
    assert request_data["values"]["uid"] == [test_label_row.label_hash]


@patch.object(Querier, "_execute")
@patch.object(EncordClientProject, "list_label_rows")
def test_workflow_complete_bundle(list_label_rows_mock: MagicMock, querier_request_mock: MagicMock, project: Project):
    label_rows_metadata = [LabelRowMetadata.from_dict(row) for row in LABEL_ROW_METADATA_BLURB]
    list_label_rows_mock.return_value = label_rows_metadata
    querier_request_mock.return_value = (True, RequestContext())

    with project.create_bundle() as bundle:
        for lr in project.list_label_rows_v2():
            lr.workflow_complete(bundle=bundle)

    querier_request_mock.assert_called_once()

    request = querier_request_mock.call_args[0][0]
    request_data = json.loads(request.data)

    assert request_data["query_type"] == "labelworkflowgraphnode"
    assert request_data["values"]["payload"]["action"] == "complete"
    assert request_data["values"]["uid"] == [lr.label_hash for lr in label_rows_metadata]
