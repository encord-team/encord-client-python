from types import SimpleNamespace
from typing import Optional
from unittest.mock import Mock
from uuid import UUID

import pytest

from encord.beta.curation_query import CurationQuery, F, RankBy, Scope
from encord.orm.storage import StorageItem as OrmStorageItem
from encord.orm.storage import StorageItemType, StorageLocationName, _CountStorageItemsResponse
from encord.storage import StorageItem
from encord.user_client import EncordUserClient

FOLDER_UUID = UUID("5f8364e8-8ccd-4f9f-9066-91e055da920d")
ITEM_UUID = UUID("00000000-0000-0000-0000-000000000001")
QUERY = CurationQuery(scope=Scope.folder(FOLDER_UUID), filters=[F.file_name.contains_text("cam")])
RANKED_QUERY = CurationQuery(scope=Scope.folder(FOLDER_UUID), rank_by=RankBy.similar_to_text("a dog"))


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


@pytest.mark.parametrize(("page_size", "sent_page_size"), [(1, 1), (1000, 1000), (5000, 1000)])
def test_query_storage_items_lowers_a_page_size_above_the_search_limit(page_size: int, sent_page_size: int) -> None:
    api_client = Mock()
    api_client.post_paged_iterator.return_value = iter([])

    _user_client(api_client).query_storage_items(QUERY, page_size=page_size)

    assert api_client.post_paged_iterator.call_args.kwargs["params"].page_size == sent_page_size


def test_query_storage_items_rejects_a_page_size_below_1_when_called() -> None:
    api_client = Mock()

    with pytest.raises(ValueError, match="page_size"):
        _user_client(api_client).query_storage_items(QUERY, page_size=0)

    api_client.post_paged_iterator.assert_not_called()


def test_query_storage_items_sends_no_page_size_for_a_ranked_query() -> None:
    api_client = Mock()
    api_client.post_paged_iterator.return_value = iter([])

    _user_client(api_client).query_storage_items(RANKED_QUERY)

    assert api_client.post_paged_iterator.call_args.kwargs["params"].page_size is None


def test_query_storage_items_rejects_a_page_size_for_a_ranked_query() -> None:
    api_client = Mock()

    with pytest.raises(ValueError, match="takes no page_size"):
        _user_client(api_client).query_storage_items(RANKED_QUERY, page_size=10)

    api_client.post_paged_iterator.assert_not_called()


def test_count_storage_items_counts_with_the_query() -> None:
    api_client = Mock()
    api_client.post.return_value = _CountStorageItemsResponse(count=8412)

    assert _user_client(api_client).count_storage_items(QUERY) == 8412

    call = api_client.post.call_args
    assert call.args == ("curation/items/count",)
    assert call.kwargs["params"] is None
    assert call.kwargs["payload"].to_dict() == {"query": QUERY.to_dict()}
    assert call.kwargs["result_type"] is _CountStorageItemsResponse
