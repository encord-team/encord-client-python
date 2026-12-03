import json
from datetime import datetime
from typing import Any, List, Optional, Type, Union
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse

import pytest
from pydantic import BaseModel
from requests import PreparedRequest, Response, Session
from requests.adapters import HTTPAdapter

from encord.configs import SshConfig
from encord.exceptions import UnknownException
from encord.http.v2.api_client import ApiClient
from encord.orm.base_dto import BaseDTO, RootModelDTO
from tests.conftest import PRIVATE_KEY
from tests.http.conftest import MockResponse


class TestPayload(BaseDTO):
    payload: str


class TestPayloadV2(BaseModel):
    payload: str


class TestPayloadV3(RootModelDTO[Union[TestPayloadV2, None]]):
    pass


class TestComplexPayload(BaseDTO):
    text: str
    number: float
    time: datetime


class TestComplexPayloadV2(BaseModel):
    text: str
    number: float
    time: datetime


@pytest.fixture
def api_client():
    return ApiClient(config=SshConfig(PRIVATE_KEY))


@pytest.mark.parametrize("payload_type", [TestPayload, TestPayloadV2, TestPayloadV3])
@pytest.mark.parametrize("allow_none", [False, True])
@patch.object(Session, "send")
def test_constructed_url_is_correct(
    send: MagicMock, api_client: ApiClient, payload_type: Type[TestPayload], allow_none: bool
) -> None:
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = None if allow_none else {"payload": "hello world"}
    mock_response.content = "null" if allow_none else json.dumps({"payload": "hello world"})
    send.return_value = mock_response

    res = [
        api_client.get("/", params=None, result_type=payload_type, allow_none=allow_none),
        api_client.get("/test", params=None, result_type=payload_type, allow_none=allow_none),
        api_client.get("/test/", params=None, result_type=payload_type, allow_none=allow_none),
        api_client.get("test/", params=None, result_type=payload_type, allow_none=allow_none),
    ]
    if allow_none:
        for r in res:
            assert r is None
    else:
        for r in res:
            assert r is not None
            if payload_type == TestPayloadV3:
                assert r.root.payload == "hello world"
            else:
                assert r.payload == "hello world"

    assert send.call_args_list[0].args[0].url == "https://api.encord.com/v2/public"
    assert send.call_args_list[1].args[0].url == "https://api.encord.com/v2/public/test"
    assert send.call_args_list[2].args[0].url == "https://api.encord.com/v2/public/test"
    assert send.call_args_list[3].args[0].url == "https://api.encord.com/v2/public/test"


@pytest.mark.parametrize("payload_type", [TestPayload, TestPayloadV2, TestPayloadV3])
@pytest.mark.parametrize("allow_none", [False, True])
@patch.object(Session, "send")
def test_payload_url_serialisation(
    send: MagicMock, api_client: ApiClient, payload_type: Type[TestPayload], allow_none: bool
) -> None:
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = None if allow_none else {"payload": "hello world"}
    mock_response.content = "null" if allow_none else json.dumps({"payload": "hello world"})
    send.return_value = mock_response

    expected_time = datetime.fromisoformat("2024-02-01T01:02:03+01:00")
    payload = TestComplexPayload(text="test", number=0.01, time=expected_time)

    res = api_client.get("/", params=payload, result_type=payload_type, allow_none=allow_none)
    if allow_none:
        assert res is None
    else:
        assert res is not None
        if payload_type == TestPayloadV3:
            assert res.root.payload == "hello world"
        else:
            assert res.payload == "hello world"

    assert (
        send.call_args_list[0].args[0].url
        == "https://api.encord.com/v2/public?text=test&number=0.01&time=2024-02-01T01%3A02%3A03%2B01%3A00"
    )


@pytest.mark.parametrize("payload_type", [TestPayload, TestPayloadV2, TestPayloadV3, None])
@pytest.mark.parametrize("param_type", [TestComplexPayload, TestComplexPayloadV2])
@patch.object(Session, "send")
def test_payload_body_serialisation(
    send: MagicMock,
    api_client: ApiClient,
    payload_type: Type[TestPayload],
    param_type: Type[TestComplexPayload],
) -> None:
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = None if payload_type is None else {"payload": "hello world"}
    mock_response.content = "null" if payload_type is None else json.dumps({"payload": "hello world"})
    send.return_value = mock_response

    expected_time = datetime.fromisoformat("2024-02-01T01:02:03+01:00")
    payload = param_type(text="test", number=0.01, time=expected_time)

    r = api_client.post("/", params=None, payload=payload, result_type=payload_type)
    if payload_type is None:
        assert r is None
    else:
        assert r is not None
        if payload_type == TestPayloadV3:
            assert r.root.payload == "hello world"
        else:
            assert r.payload == "hello world"

    assert send.call_args_list[0].args[0].url == "https://api.encord.com/v2/public"
    assert (
        send.call_args_list[0].args[0].body == b'{"text": "test", "number": 0.01, "time": "2024-02-01T01:02:03+01:00"}'
    )


@pytest.mark.parametrize("status_code", [200, 201, 202])
def test_any_2xx_with_body_is_a_success(status_code: int, api_client: ApiClient, mock_http_client) -> None:
    mock_http_client.respond_with(MockResponse(status_code=status_code, json_body={"payload": "hello world"}))

    res = api_client.post("/", params=None, payload=None, result_type=TestPayload)

    assert res.payload == "hello world"


def test_status_just_past_2xx_is_an_error(api_client: ApiClient, mock_http_client) -> None:
    mock_http_client.respond_with(MockResponse(status_code=300, json_body={"payload": "hello world"}))

    with pytest.raises(UnknownException):
        api_client.post("/", params=None, payload=None, result_type=TestPayload)


class _PageParams(BaseDTO):
    page_token: Optional[str] = None
    page_size: int


def test_post_paged_iterator_sends_the_same_body_for_every_page(api_client: ApiClient) -> None:
    pages = [
        {"results": [{"payload": "a"}, {"payload": "b"}], "nextPageToken": "t1"},
        # A page can be empty and still have a next one: search drops files deleted since Curation saw them.
        {"results": [], "nextPageToken": "t2"},
        {"results": [{"payload": "c"}], "nextPageToken": None},
    ]
    sent: List[PreparedRequest] = []

    def send(adapter: HTTPAdapter, request: PreparedRequest, **kwargs: Any) -> Response:
        sent.append(request)
        response = Response()
        response.status_code = 200
        response._content = json.dumps(pages[len(sent) - 1]).encode()
        return response

    with patch.object(HTTPAdapter, "send", new=send):
        results = api_client.post_paged_iterator(
            "items/search",
            params=_PageParams(page_size=2),
            payload=TestPayload(payload="query"),
            result_type=TestPayload,
        )
        assert [result.payload for result in results] == ["a", "b", "c"]

    assert [request.method for request in sent] == ["POST", "POST", "POST"]
    assert [json.loads(request.body) for request in sent] == [{"payload": "query"}] * 3
    assert [parse_qs(urlparse(request.url).query).get("pageToken") for request in sent] == [None, ["t1"], ["t2"]]
    assert all(parse_qs(urlparse(request.url).query)["pageSize"] == ["2"] for request in sent)
