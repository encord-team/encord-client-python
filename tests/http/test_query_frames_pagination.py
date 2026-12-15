import json
from typing import Any, List
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse
from uuid import UUID

import pytest
from requests import PreparedRequest, Response
from requests.adapters import HTTPAdapter

from encord.beta.curation_query import CurationFrame, CurationQuery, F, Scope
from encord.user_client import EncordUserClient


@pytest.mark.parametrize(
    ("frame_numbers_by_page", "expected_frame_numbers"),
    [
        pytest.param([[], [25]], [25], id="empty-first-page"),
        pytest.param([[24], [], [25]], [24, 25], id="empty-middle-page"),
        pytest.param([[], [], [25]], [25], id="consecutive-empty-pages"),
        pytest.param([[25], []], [25], id="empty-final-page"),
        pytest.param([[], []], [], id="only-empty-pages"),
    ],
)
def test_query_frames_follows_page_tokens_until_the_final_page(
    user_client: EncordUserClient, frame_numbers_by_page: List[List[int]], expected_frame_numbers: List[int]
) -> None:
    item_uuid = UUID("00000000-0000-0000-0000-000000000001")
    query = CurationQuery(
        scope=Scope.folder("5f8364e8-8ccd-4f9f-9066-91e055da920d"),
        filters=[F.frame.metadata("pos.L_elbow").gte(-1.0)],
    )
    sent_requests: List[PreparedRequest] = []

    def send(adapter: HTTPAdapter, request: PreparedRequest, **kwargs: Any) -> Response:
        page_index = len(sent_requests)
        sent_requests.append(request)
        response = Response()
        response.status_code = 200
        response._content = json.dumps(
            {
                "results": [
                    {"itemUuid": str(item_uuid), "frame": frame} for frame in frame_numbers_by_page[page_index]
                ],
                "nextPageToken": f"cursor-{page_index + 1}" if page_index + 1 < len(frame_numbers_by_page) else None,
            }
        ).encode()
        return response

    with patch.object(HTTPAdapter, "send", new=send):
        frames = list(user_client.query_frames(query, page_size=1))

    assert frames == [CurationFrame(item_uuid=item_uuid, frame=frame) for frame in expected_frame_numbers]
    assert all(urlparse(request.url).path == "/v2/public/curation/frames/search" for request in sent_requests)
    assert [parse_qs(urlparse(request.url).query).get("pageToken") for request in sent_requests] == [None] + [
        [f"cursor-{page_index}"] for page_index in range(1, len(frame_numbers_by_page))
    ]
