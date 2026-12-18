from types import SimpleNamespace
from typing import Optional
from unittest.mock import Mock
from uuid import UUID

import pytest

from encord.beta.curation_query import (
    CurationEmbeddingField,
    CurationFields,
    CurationFrame,
    CurationMetadataField,
    CurationQuery,
    F,
    RankBy,
    Scope,
)
from encord.orm.storage import StorageItem as OrmStorageItem
from encord.orm.storage import StorageItemType, StorageLocationName, _CurationCountResponse
from encord.storage import StorageItem
from encord.user_client import EncordUserClient

FOLDER_UUID = UUID("5f8364e8-8ccd-4f9f-9066-91e055da920d")
ITEM_UUID = UUID("00000000-0000-0000-0000-000000000001")
QUERY = CurationQuery(scope=Scope.folder(FOLDER_UUID), filters=[F.file_name.contains_text("cam")])
RANKED_QUERY = CurationQuery(scope=Scope.folder(FOLDER_UUID), rank_by=RankBy.similar_to_text("a dog"))
SEARCHES = ["query_storage_items", "query_frames"]


def _user_client(api_client: Mock) -> EncordUserClient:
    user_client = EncordUserClient.__new__(EncordUserClient)
    user_client._api_client = api_client
    return user_client


def test_query_storage_items_searches_with_the_query_and_returns_storage_items() -> None:
    api_client = Mock()
    api_client.post_paged_iterator.return_value = iter([SimpleNamespace(uuid=ITEM_UUID)])

    items = list(_user_client(api_client).query_storage_items(QUERY, get_signed_urls=True))

    assert [type(item) for item in items] == [StorageItem]
    assert items[0].uuid == ITEM_UUID
    call = api_client.post_paged_iterator.call_args
    assert call.args == ("curation/items/search",)
    assert call.kwargs["params"].to_dict() == {"include": "signedUrl"}
    assert call.kwargs["payload"].to_dict() == {"query": QUERY.to_dict()}
    assert call.kwargs["result_type"] is OrmStorageItem


def test_query_frames_searches_with_the_query_and_returns_frames() -> None:
    api_client = Mock()
    frame = CurationFrame(item_uuid=ITEM_UUID, frame=25)
    api_client.post_paged_iterator.return_value = iter([frame])

    frames = list(_user_client(api_client).query_frames(QUERY, page_size=10))

    assert frames == [frame]
    call = api_client.post_paged_iterator.call_args
    assert call.args == ("curation/frames/search",)
    assert call.kwargs["params"].to_dict() == {"pageSize": 10}
    assert call.kwargs["payload"].to_dict() == {"query": QUERY.to_dict()}
    assert call.kwargs["result_type"] is CurationFrame


@pytest.mark.parametrize(
    ("include_client_metadata", "get_signed_urls", "sent_include"),
    [
        (False, False, None),
        (True, False, "clientMetadata"),
        (True, True, "clientMetadata,signedUrl"),
    ],
)
def test_query_storage_items_asks_only_for_the_fields_requested(
    include_client_metadata: bool, get_signed_urls: bool, sent_include: Optional[str]
) -> None:
    api_client = Mock()
    api_client.post_paged_iterator.return_value = iter([])

    list(
        _user_client(api_client).query_storage_items(
            QUERY, include_client_metadata=include_client_metadata, get_signed_urls=get_signed_urls
        )
    )

    assert api_client.post_paged_iterator.call_args.kwargs["params"].include == sent_include


def test_storage_item_without_requested_metadata_has_none() -> None:
    """The search route sends `clientMetadata: null` when the request left it out, not `"{}"`."""
    orm_item = OrmStorageItem.from_dict(
        {
            "uuid": str(ITEM_UUID),
            "parent": str(FOLDER_UUID),
            "itemType": StorageItemType.IMAGE.value,
            "name": "a.jpg",
            "clientMetadata": None,
            "owner": "someone@example.com",
            "createdAt": "2026-11-17T09:30:00.000Z",
            "lastEditedAt": "2026-11-17T09:30:00.000Z",
            "backedDataUnitsCount": 0,
            "storageLocation": StorageLocationName.GCP.value,
            **dict.fromkeys(
                [
                    "integrationHash",
                    "url",
                    "signedUrl",
                    "fileSize",
                    "mimeType",
                    "duration",
                    "fps",
                    "height",
                    "width",
                    "dicomInstanceUid",
                    "dicomStudyUid",
                    "dicomSeriesUid",
                    "frameCount",
                    "audioSampleRate",
                    "audioBitDepth",
                    "audioCodec",
                    "audioNumChannels",
                ]
            ),
        }
    )

    assert StorageItem(Mock(), orm_item).client_metadata is None


@pytest.mark.parametrize("search", SEARCHES)
@pytest.mark.parametrize(("page_size", "sent_page_size"), [(1, 1), (1000, 1000), (5000, 1000)])
def test_search_lowers_a_page_size_above_the_search_limit(search: str, page_size: int, sent_page_size: int) -> None:
    api_client = Mock()
    api_client.post_paged_iterator.return_value = iter([])

    getattr(_user_client(api_client), search)(QUERY, page_size=page_size)

    assert api_client.post_paged_iterator.call_args.kwargs["params"].page_size == sent_page_size


@pytest.mark.parametrize("search", SEARCHES)
def test_search_rejects_a_page_size_below_1_when_called(search: str) -> None:
    api_client = Mock()

    with pytest.raises(ValueError, match="page_size"):
        getattr(_user_client(api_client), search)(QUERY, page_size=0)

    api_client.post_paged_iterator.assert_not_called()


@pytest.mark.parametrize("search", SEARCHES)
def test_search_sends_no_page_size_for_a_ranked_query(search: str) -> None:
    api_client = Mock()
    api_client.post_paged_iterator.return_value = iter([])

    getattr(_user_client(api_client), search)(RANKED_QUERY)

    assert api_client.post_paged_iterator.call_args.kwargs["params"].page_size is None


@pytest.mark.parametrize("search", SEARCHES)
def test_search_rejects_a_page_size_for_a_ranked_query(search: str) -> None:
    api_client = Mock()

    with pytest.raises(ValueError, match="takes no page_size"):
        getattr(_user_client(api_client), search)(RANKED_QUERY, page_size=10)

    api_client.post_paged_iterator.assert_not_called()


@pytest.mark.parametrize(
    ("count", "path"), [("count_storage_items", "curation/items/count"), ("count_frames", "curation/frames/count")]
)
def test_count_counts_with_the_query(count: str, path: str) -> None:
    api_client = Mock()
    api_client.post.return_value = _CurationCountResponse(count=8412)

    assert getattr(_user_client(api_client), count)(QUERY) == 8412

    call = api_client.post.call_args
    assert call.args == (path,)
    assert call.kwargs["params"] is None
    assert call.kwargs["payload"].to_dict() == {"query": QUERY.to_dict()}
    assert call.kwargs["result_type"] is _CurationCountResponse


def test_get_curation_fields_reads_the_fields_of_the_scope_folder() -> None:
    api_client = Mock()
    api_client.get.side_effect = lambda path, params, result_type: result_type.from_dict(
        {
            "metadata": [{"key": "site", "type": "varchar"}],
            "frameMetadata": [{"key": "weather", "type": "enum"}],
            "customEmbeddings": [{"key": "clip-custom", "size": 512}, {"key": "dino", "size": 768}],
            "frameCustomEmbeddings": [{"key": "dino", "size": 768}],
        }
    )

    fields = _user_client(api_client).get_curation_fields(Scope.folder(FOLDER_UUID))

    api_client.get.assert_called_once_with(
        f"curation/folders/{FOLDER_UUID}/fields", params=None, result_type=CurationFields
    )
    assert fields.metadata == [CurationMetadataField(key="site", type="varchar")]
    assert fields.frame_metadata == [CurationMetadataField(key="weather", type="enum")]
    assert fields.custom_embeddings == [
        CurationEmbeddingField(key="clip-custom", size=512),
        CurationEmbeddingField(key="dino", size=768),
    ]
    assert fields.frame_custom_embeddings == [CurationEmbeddingField(key="dino", size=768)]
