from datetime import datetime, timedelta, timezone
from typing import Any, Dict
from unittest.mock import MagicMock
from uuid import UUID

import pytest
from pydantic import ValidationError

from encord.beta.curation_query import CurationFrame, CurationQuery, F, Filter, Rank, RankBy, Scope
from encord.exceptions import EncordException
from encord.orm.storage import StorageItemType
from encord.storage import StorageFolder, StorageItem

FOLDER_UUID = UUID("5f8364e8-8ccd-4f9f-9066-91e055da920d")
ITEM_UUID = UUID("c1f0b9a4-0000-0000-0000-000000000001")
WIRE_SCOPE = {"type": "folder", "folderUuid": str(FOLDER_UUID)}
UPLOADED_AT = datetime(2026, 10, 18, 9, tzinfo=timezone(timedelta(hours=1)))


def test_curation_frames_can_be_deduplicated_and_used_as_dictionary_keys() -> None:
    frame = CurationFrame(item_uuid=ITEM_UUID, frame=25)
    same_frame = CurationFrame.from_dict(frame.to_dict())
    next_frame = CurationFrame(item_uuid=ITEM_UUID, frame=26)

    assert len({frame, same_frame, next_frame}) == 2
    assert {frame: "match"}[same_frame] == "match"


def test_curation_frame_cannot_change_after_becoming_a_dictionary_key() -> None:
    frame = CurationFrame(item_uuid=ITEM_UUID, frame=25)
    matches = {frame: "match"}

    with pytest.raises(ValidationError, match="frozen_instance"):
        frame.frame = 26

    assert matches[CurationFrame(item_uuid=ITEM_UUID, frame=25)] == "match"


@pytest.mark.parametrize(
    ("condition", "wire_condition"),
    [
        (F.file_name.eq("a.jpg"), {"type": "fileName", "operator": "eq", "value": "a.jpg"}),
        (F.file_name.is_in(["a.jpg", "b.jpg"]), {"type": "fileName", "operator": "in", "value": ["a.jpg", "b.jpg"]}),
        (F.file_name.not_in(["a.jpg"]), {"type": "fileName", "operator": "notIn", "value": ["a.jpg"]}),
        (F.file_name.contains_text("cam"), {"type": "fileName", "operator": "containsText", "value": "cam"}),
        (F.file_name.not_contains_text("tmp"), {"type": "fileName", "operator": "notContainsText", "value": "tmp"}),
        (F.data_type.eq(StorageItemType.IMAGE_GROUP), {"type": "dataType", "operator": "eq", "value": "imageGroup"}),
        (
            F.data_type.is_in([StorageItemType.VIDEO, StorageItemType.PLAIN_TEXT]),
            {"type": "dataType", "operator": "in", "value": ["video", "plainText"]},
        ),
        (
            F.data_type.not_in([StorageItemType.IMAGE_SEQUENCE]),
            {"type": "dataType", "operator": "notIn", "value": ["imageSequence"]},
        ),
        (F.mime_type.eq("image/jpeg"), {"type": "mimeType", "operator": "eq", "value": "image/jpeg"}),
        (F.mime_type.is_in(["image/png"]), {"type": "mimeType", "operator": "in", "value": ["image/png"]}),
        (F.mime_type.not_in(["video/mp4"]), {"type": "mimeType", "operator": "notIn", "value": ["video/mp4"]}),
        (
            F.uploaded_at.gte(UPLOADED_AT),
            {"type": "uploadedAt", "operator": "gte", "value": "2026-10-18T09:00:00+01:00"},
        ),
        (
            F.uploaded_at.lte(UPLOADED_AT),
            {"type": "uploadedAt", "operator": "lte", "value": "2026-10-18T09:00:00+01:00"},
        ),
        (F.metadata("weather").eq("rain"), {"type": "metadata", "key": "weather", "operator": "eq", "value": "rain"}),
        (
            F.metadata("weather").is_in(["rain", "fog"]),
            {"type": "metadata", "key": "weather", "operator": "in", "value": ["rain", "fog"]},
        ),
        (
            F.metadata("weather").not_in(["snow"]),
            {"type": "metadata", "key": "weather", "operator": "notIn", "value": ["snow"]},
        ),
        (
            F.metadata("notes").contains_text("wet"),
            {"type": "metadata", "key": "notes", "operator": "containsText", "value": "wet"},
        ),
        (
            F.metadata("notes").not_contains_text("dry"),
            {"type": "metadata", "key": "notes", "operator": "notContainsText", "value": "dry"},
        ),
        (F.metadata("speed").gte(60), {"type": "metadata", "key": "speed", "operator": "gte", "value": 60}),
        (
            F.metadata("captured_at").lte(UPLOADED_AT),
            {"type": "metadata", "key": "captured_at", "operator": "lte", "value": "2026-10-18T09:00:00+01:00"},
        ),
        (
            F.frame.metadata("gripper").eq("open"),
            {"type": "frameMetadata", "key": "gripper", "operator": "eq", "value": "open"},
        ),
        (
            F.frame.metadata("weather").is_in(["rain"]),
            {"type": "frameMetadata", "key": "weather", "operator": "in", "value": ["rain"]},
        ),
        (
            F.frame.metadata("notes").contains_text("wet"),
            {"type": "frameMetadata", "key": "notes", "operator": "containsText", "value": "wet"},
        ),
        (F.frame.metadata("speed").gte(60), {"type": "frameMetadata", "key": "speed", "operator": "gte", "value": 60}),
        (
            F.frame.metadata("captured_at").lte(UPLOADED_AT),
            {"type": "frameMetadata", "key": "captured_at", "operator": "lte", "value": "2026-10-18T09:00:00+01:00"},
        ),
        (F.frame.metric("width").gte(640), {"type": "frameMetric", "key": "width", "operator": "gte", "value": 640}),
        (
            F.frame.metric("sharpness").gte(0.35),
            {"type": "frameMetric", "key": "sharpness", "operator": "gte", "value": 0.35},
        ),
        (
            F.frame.metric("uniqueness").lte(0.9),
            {"type": "frameMetric", "key": "uniqueness", "operator": "lte", "value": 0.9},
        ),
        (F.metric("fileSize").lte(1_000), {"type": "metric", "key": "fileSize", "operator": "lte", "value": 1_000}),
    ],
)
def test_query_round_trips_through_wire_format(condition: Filter, wire_condition: Dict[str, Any]) -> None:
    query = CurationQuery(scope=Scope.folder(FOLDER_UUID), filters=[condition])
    wire_query = {"scope": WIRE_SCOPE, "filters": [wire_condition]}

    assert query.to_dict() == wire_query
    assert CurationQuery.from_dict(wire_query) == query


def test_query_round_trips_file_and_frame_conditions_together() -> None:
    query = CurationQuery(
        scope=Scope.folder(FOLDER_UUID),
        filters=[
            F.metric("fileSize").lte(1_000),
            F.frame.metadata("weather").eq("rain"),
            F.frame.metric("width").gte(640),
        ],
    )

    assert CurationQuery.from_dict(query.to_dict()) == query


@pytest.mark.parametrize(
    ("rank_by", "wire_rank_by"),
    [
        (
            RankBy.similar_to_files([ITEM_UUID]),
            {"type": "similarToFiles", "itemUuids": [str(ITEM_UUID)], "topK": 100},
        ),
        (RankBy.similar_to_text("a dog", top_k=1000), {"type": "similarToText", "text": "a dog", "topK": 1000}),
        (
            RankBy.similar_to_frames([CurationFrame(item_uuid=ITEM_UUID, frame=25)], top_k=10),
            {"type": "similarToFrames", "frames": [{"itemUuid": str(ITEM_UUID), "frame": 25}], "topK": 10},
        ),
        (
            RankBy.similar_to_vector([0.1, -0.2], embedding="dino", top_k=5),
            {"type": "similarToVector", "vector": [0.1, -0.2], "embedding": "dino", "topK": 5},
        ),
    ],
)
def test_ranked_query_round_trips_through_wire_format(rank_by: Rank, wire_rank_by: Dict[str, Any]) -> None:
    query = CurationQuery(scope=Scope.folder(FOLDER_UUID), rank_by=rank_by)
    wire_query = {"scope": WIRE_SCOPE, "filters": [], "rankBy": wire_rank_by}

    assert query.to_dict() == wire_query
    assert CurationQuery.from_dict(wire_query) == query


@pytest.mark.parametrize("component", [True, "0.2", float("nan"), float("inf")])
def test_similar_to_vector_rejects_invalid_components(component: Any) -> None:
    with pytest.raises(ValidationError, match=r"vector\.1"):
        RankBy.similar_to_vector([0.1, component], embedding="dino")


@pytest.mark.parametrize(
    "file",
    [ITEM_UUID, str(ITEM_UUID), MagicMock(spec=StorageItem, uuid=ITEM_UUID)],
    ids=["uuid", "str", "storage-item"],
)
def test_similar_to_files_accepts_files_or_uuids(file: Any) -> None:
    assert RankBy.similar_to_files([file]).item_uuids == [ITEM_UUID]


def test_from_dict_defaults_filters_to_empty() -> None:
    assert CurationQuery.from_dict({"scope": WIRE_SCOPE}) == CurationQuery(scope=Scope.folder(FOLDER_UUID))


@pytest.mark.parametrize(
    "folder",
    [FOLDER_UUID, str(FOLDER_UUID), MagicMock(spec=StorageFolder, uuid=FOLDER_UUID)],
    ids=["uuid", "str", "storage-folder"],
)
def test_folder_scope_accepts_folder_or_uuid(folder: Any) -> None:
    assert Scope.folder(folder).folder_uuid == FOLDER_UUID


@pytest.mark.parametrize(
    "wire_query",
    [
        pytest.param({"scope": WIRE_SCOPE, "filters": [{"type": "or", "filters": []}]}, id="unknown-filter-type"),
        pytest.param(
            {"scope": WIRE_SCOPE, "filters": [{"type": "fileName", "operator": "eq", "value": "a", "flag": True}]},
            id="unknown-condition-key",
        ),
        pytest.param({"scope": WIRE_SCOPE, "filters": [], "limit": 10}, id="unknown-query-key"),
        pytest.param(
            {
                "scope": WIRE_SCOPE,
                "rankBy": {
                    "type": "similarToFrames",
                    "frames": [{"itemUuid": str(ITEM_UUID), "frame": 25, "weight": 0.2}],
                },
            },
            id="unknown-frame-reference-key",
        ),
        pytest.param(
            {"scope": WIRE_SCOPE, "filters": [{"type": "metric", "key": "width", "operator": "gte", "value": 1}]},
            id="frame-metric-as-file-metric",
        ),
        pytest.param(
            {
                "scope": WIRE_SCOPE,
                "filters": [{"type": "frameMetric", "key": "fileSize", "operator": "gte", "value": 1}],
            },
            id="file-metric-as-frame-metric",
        ),
        pytest.param(
            {
                "scope": WIRE_SCOPE,
                "filters": [{"type": "frameMetadata", "key": "gripper", "operator": "notIn", "value": ["open"]}],
            },
            id="frame-metadata-exclusion",
        ),
    ],
)
def test_from_dict_rejects_queries_it_cannot_represent(wire_query: Dict[str, Any]) -> None:
    # Dropping what it can't represent would widen the query.
    with pytest.raises(EncordException):
        CurationQuery.from_dict(wire_query)
