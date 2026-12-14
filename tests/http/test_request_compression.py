"""gzip compression of large legacy `/public` request bodies.

The SDK sends a large body gzip-compressed (`Content-Encoding: gzip`) once the server has said it
accepts that, with `Accept-Encoding: gzip` on a response. Until then, and against a server that
never says so, bodies go out as plain JSON exactly as before. The signature still covers the
uncompressed JSON.
"""

import gzip
import hashlib
import random
from typing import Union

import pytest
import requests
from requests.structures import CaseInsensitiveDict

from encord.configs import SshConfig, UserConfig
from encord.exceptions import EncordException, PayloadTooLargeError, RateLimitExceededError
from encord.http import querier as querier_module
from encord.http.constants import DEFAULT_COMPRESSION_LEVEL, DEFAULT_COMPRESSION_THRESHOLD_BYTES, RequestsSettings
from encord.http.querier import Querier, _announces_gzip
from tests.conftest import PRIVATE_KEY
from tests.http.conftest import MockHttpClient, MockResponse

DOMAIN = "https://api.encord.com"
OTHER_DOMAIN = "https://api.us.encord.com"

SUCCESS_ENVELOPE = {"status": 200, "response": {"value": "ok"}}
ANNOUNCES_GZIP = {"Accept-Encoding": "gzip"}

# Comfortably over the default threshold once wrapped in the request envelope.
LARGE_PAYLOAD = {"labels": "x" * (DEFAULT_COMPRESSION_THRESHOLD_BYTES + 1024)}
SMALL_PAYLOAD = {"labels": "x"}

# Large enough for the client's compression ratio check to apply.
OVER_RATIO_FLOOR = 11 * 1024 * 1024

# The server's 413 errors for a gzip body over its ratio and size limits.
RATIO_CAP_413 = MockResponse(
    status_code=413, json_body={"detail": "Request payload compression ratio exceeds 100:1"}, headers=ANNOUNCES_GZIP
)
SIZE_CAP_413 = MockResponse(
    status_code=413,
    json_body={"detail": "Decompressed request payload exceeds 2147483648 bytes limit"},
    headers=ANNOUNCES_GZIP,
)


@pytest.fixture(autouse=True)
def no_domain_known_to_accept_gzip(monkeypatch):
    """Support is remembered for the life of the process; start each test from nothing learned."""
    monkeypatch.setattr(querier_module, "_domains_accepting_gzip_requests", set())


def _querier(domain: str = DOMAIN, **settings) -> Querier:
    return Querier(config=SshConfig(PRIVATE_KEY, domain=domain, requests_settings=RequestsSettings(**settings)))


def _send(querier: Querier, payload=None) -> None:
    querier.basic_setter(object, "uid", payload=LARGE_PAYLOAD if payload is None else payload)


def _body_bytes(request: requests.PreparedRequest) -> bytes:
    body: Union[str, bytes, None] = request.body  # type: ignore[assignment]
    assert body is not None
    return body.encode() if isinstance(body, str) else body


def _is_compressed(request: requests.PreparedRequest) -> bool:
    return request.headers.get("Content-Encoding") == "gzip"


def _announce(mock_http_client: MockHttpClient) -> MockHttpClient:
    return mock_http_client.respond_with(MockResponse(json_body=SUCCESS_ENVELOPE, headers=ANNOUNCES_GZIP))


def test_large_bodies_are_compressed_once_the_server_announces_support(mock_http_client):
    _announce(mock_http_client)
    querier = _querier()

    _send(querier)
    _send(querier)

    first, second = mock_http_client.sent_requests
    assert not _is_compressed(first), "nothing is known about the server before its first response"
    assert "Content-Encoding" not in first.headers
    assert _is_compressed(second)
    assert gzip.decompress(_body_bytes(second)) == _body_bytes(first), "the compressed body is the same JSON"
    assert int(second.headers["Content-Length"]) == len(_body_bytes(second)) < len(_body_bytes(first)) // 10


def test_the_signature_covers_the_uncompressed_body(mock_http_client):
    """The server verifies the signature after decompressing, so it must be over the plain JSON."""
    _announce(mock_http_client)
    querier = _querier()

    _send(querier)
    _send(querier)

    compressed = mock_http_client.sent_requests[1]
    public_key_hex, signature_hex = compressed.headers["Authorization"].split(":")
    signed_hash = hashlib.sha256(gzip.decompress(_body_bytes(compressed))).digest()
    PRIVATE_KEY.public_key().verify(bytes.fromhex(signature_hex), signed_hash)  # raises if it does not match
    assert public_key_hex == SshConfig(PRIVATE_KEY).public_key_hex


def test_bodies_are_never_compressed_without_the_servers_announcement(mock_http_client):
    """A new SDK against a server that cannot decompress: plain JSON, as before."""
    mock_http_client.respond_with(MockResponse(json_body=SUCCESS_ENVELOPE))
    querier = _querier()

    _send(querier)
    _send(querier)

    assert not any(_is_compressed(r) for r in mock_http_client.sent_requests)


def test_compression_can_be_turned_off(mock_http_client):
    _announce(mock_http_client)
    querier = _querier(compress_request_bodies=False)

    _send(querier)
    _send(querier)

    assert not any(_is_compressed(r) for r in mock_http_client.sent_requests)


def test_only_bodies_over_the_threshold_are_compressed(mock_http_client):
    _announce(mock_http_client)
    _send(_querier(), SMALL_PAYLOAD)
    body_size = len(_body_bytes(mock_http_client.sent_requests[0]))

    _send(_querier(), SMALL_PAYLOAD)
    _send(_querier(compression_threshold_bytes=body_size), SMALL_PAYLOAD)
    _send(_querier(compression_threshold_bytes=body_size - 1), SMALL_PAYLOAD)

    default_threshold, at_threshold, over_threshold = mock_http_client.sent_requests[1:]
    assert not _is_compressed(default_threshold), "a small body is not worth compressing"
    assert not _is_compressed(at_threshold)
    assert _is_compressed(over_threshold)


def test_support_is_remembered_per_domain_across_clients(mock_http_client):
    _announce(mock_http_client)
    _send(_querier(DOMAIN))

    _send(_querier(DOMAIN))
    _send(Querier(UserConfig(SshConfig(PRIVATE_KEY, domain=DOMAIN))))
    _send(_querier(OTHER_DOMAIN))

    _, same_domain, user_endpoint, other_domain = mock_http_client.sent_requests
    assert _is_compressed(same_domain), "a new client for the same domain reuses what was learned"
    assert user_endpoint.url == f"{DOMAIN}/public/user"
    assert _is_compressed(user_endpoint), "/public/user is served by the same server as /public"
    assert not _is_compressed(other_domain), "another domain has to announce support itself"


def test_support_is_learned_from_error_responses_too(mock_http_client):
    mock_http_client.respond_with(MockResponse(status_code=429, headers=ANNOUNCES_GZIP))
    querier = _querier()
    with pytest.raises(RateLimitExceededError):
        _send(querier)

    _announce(mock_http_client)
    _send(querier)

    assert _is_compressed(mock_http_client.sent_requests[1])


def test_support_is_forgotten_when_the_api_stops_announcing_it(mock_http_client):
    """Once a response comes without the header, go back to plain JSON."""
    querier = _querier()
    _announce(mock_http_client)
    _send(querier)

    mock_http_client.respond_with(MockResponse(json_body=SUCCESS_ENVELOPE))
    _send(querier)
    _send(querier)

    assert _is_compressed(mock_http_client.sent_requests[1])
    assert not _is_compressed(mock_http_client.sent_requests[2])


def test_the_default_compression_level_is_3(mock_http_client):
    """Level 3 balances size against CPU time for label JSON."""
    assert RequestsSettings().compression_level == DEFAULT_COMPRESSION_LEVEL == 3

    _announce(mock_http_client)
    querier = _querier()
    _send(querier)
    _send(querier)

    plain, compressed = mock_http_client.sent_requests
    assert _body_bytes(compressed) == gzip.compress(_body_bytes(plain), compresslevel=3, mtime=0)


@pytest.mark.parametrize("level", [1, 6, 9])
def test_the_configured_compression_level_is_used(level, mock_http_client):
    _announce(mock_http_client)
    querier = _querier(compression_level=level)
    _send(querier)
    _send(querier)

    plain, compressed = mock_http_client.sent_requests
    assert _body_bytes(compressed) == gzip.compress(_body_bytes(plain), compresslevel=level, mtime=0)


@pytest.mark.parametrize(
    "level, error",
    [
        pytest.param(0, ValueError, id="zero"),
        pytest.param(10, ValueError, id="ten"),
        pytest.param(-1, ValueError, id="negative"),
        pytest.param("3", TypeError, id="string"),
        pytest.param(3.0, TypeError, id="float"),
        pytest.param(True, TypeError, id="bool"),
    ],
)
def test_an_invalid_compression_level_fails_when_the_settings_are_made(level, error):
    """Not later, from `gzip.compress` in the middle of a request."""
    with pytest.raises(error, match="compression_level must be"):
        RequestsSettings(compression_level=level)


def test_the_ratio_guard_measures_the_body_as_compressed_at_the_configured_level(monkeypatch, mock_http_client):
    """A higher level compresses repetitive data further, which can take a body past the server's ratio limit.

    The ratios are measured here rather than hard-coded, since they vary a little between zlib builds;
    the guard's limit is put between them.
    """
    rng = random.Random(0)
    payload = {"labels": "x" * OVER_RATIO_FLOOR, "noise": rng.randbytes(190_000).hex()}
    _announce(mock_http_client)
    _send(_querier(compress_request_bodies=False), payload)
    plain = _body_bytes(mock_http_client.sent_requests[0])
    ratio_at_3 = len(plain) / len(gzip.compress(plain, compresslevel=3, mtime=0))
    ratio_at_9 = len(plain) / len(gzip.compress(plain, compresslevel=9, mtime=0))
    assert ratio_at_9 > ratio_at_3 * 1.05, "this body should compress noticeably better at level 9"
    monkeypatch.setattr(querier_module, "_MAX_SAFE_COMPRESSION_RATIO", (ratio_at_3 + ratio_at_9) / 2)

    _send(_querier(), payload)
    _send(_querier(compression_level=9), payload)

    at_level_3, at_level_9 = mock_http_client.sent_requests[1:]
    assert _is_compressed(at_level_3)
    assert not _is_compressed(at_level_9)


@pytest.mark.parametrize("status_code", [500, 502, 503])
def test_a_server_error_without_the_header_does_not_forget_support(status_code, mock_http_client):
    """A server error says nothing about compression support either way."""
    querier = _querier()
    _announce(mock_http_client)
    _send(querier)

    mock_http_client.respond_with(MockResponse(status_code=status_code, body=b"<html>error</html>"))
    with pytest.raises(EncordException):
        _send(querier)

    _announce(mock_http_client)
    _send(querier)

    assert _is_compressed(mock_http_client.sent_requests[2])


def test_retries_resend_the_compressed_body(queued_response_server):
    server = queued_response_server(
        MockResponse(json_body=SUCCESS_ENVELOPE, headers=ANNOUNCES_GZIP),
        MockResponse(status_code=503),
        MockResponse(json_body=SUCCESS_ENVELOPE, headers=ANNOUNCES_GZIP),
    )
    querier = _querier(server.domain, max_retries=1, backoff_factor=0.0)

    querier.basic_put(object, "uid", payload=LARGE_PAYLOAD)
    querier.basic_put(object, "uid", payload=LARGE_PAYLOAD)

    plain, attempt, retry = server.handled_requests
    assert attempt.headers["Content-Encoding"] == retry.headers["Content-Encoding"] == "gzip"
    assert retry.body == attempt.body
    assert gzip.decompress(retry.body) == plain.body


def _label_like_payload(size: int) -> dict:
    """JSON that compresses about as well as real label data: far less than 50:1."""
    rng = random.Random(0)
    words = ["objectHash", "featureHash", "x", "y", "0.4213", "0.1377", "polygon", "manualAnnotation", "true"]
    return {"labels": " ".join(rng.choice(words) + str(rng.randrange(10_000)) for _ in range(size // 8))}


def test_a_body_too_repetitive_for_the_servers_ratio_limit_is_sent_plain(mock_http_client):
    """A large body that compresses too far for the server is sent as plain JSON.

    Plain JSON of the same size is accepted, so this keeps compression from turning an acceptable
    save (a long run of bitmask data, say) into a 413.
    """
    _announce(mock_http_client)
    querier = _querier()
    _send(querier)

    _send(querier, {"labels": "x" * OVER_RATIO_FLOOR})

    over_ratio = mock_http_client.sent_requests[1]
    assert not _is_compressed(over_ratio)
    assert len(_body_bytes(over_ratio)) > OVER_RATIO_FLOOR


def test_a_large_body_with_an_ordinary_ratio_is_compressed(mock_http_client):
    _announce(mock_http_client)
    querier = _querier()
    _send(querier)

    _send(querier, _label_like_payload(OVER_RATIO_FLOOR))

    sent = mock_http_client.sent_requests[1]
    assert _is_compressed(sent)
    decompressed = gzip.decompress(_body_bytes(sent))
    assert len(decompressed) > OVER_RATIO_FLOOR
    assert len(decompressed) < 50 * len(_body_bytes(sent))


def test_a_highly_repetitive_body_under_the_ratio_floor_is_compressed(mock_http_client):
    """Below the size where the ratio check applies, repetitive bodies are compressed and gain the most."""
    _announce(mock_http_client)
    querier = _querier()
    _send(querier)

    _send(querier, {"labels": "x" * (9 * 1024 * 1024)})

    sent = mock_http_client.sent_requests[1]
    assert _is_compressed(sent)
    assert len(gzip.decompress(_body_bytes(sent))) > 100 * len(_body_bytes(sent))


def test_a_ratio_limit_rejection_is_resent_once_as_plain_json(queued_response_server):
    """A backstop for the check above: the server refuses such a body before acting on the request."""
    server = queued_response_server(
        MockResponse(json_body=SUCCESS_ENVELOPE, headers=ANNOUNCES_GZIP),
        RATIO_CAP_413,
        MockResponse(json_body=SUCCESS_ENVELOPE, headers=ANNOUNCES_GZIP),
    )
    querier = _querier(server.domain, backoff_factor=0.0)

    _send(querier)  # basic_setter: not retryable, so not idempotent
    _send(querier)
    _send(querier)

    _, rejected, resent, next_request = server.handled_requests
    assert rejected.headers["Content-Encoding"] == "gzip"
    assert "Content-Encoding" not in resent.headers
    assert resent.body == gzip.decompress(rejected.body)
    assert resent.headers["Authorization"] == rejected.headers["Authorization"], "the signature is over the JSON"
    assert next_request.headers["Content-Encoding"] == "gzip", "the domain still accepts gzip"


def test_a_ratio_limit_rejection_is_resent_only_once(queued_response_server):
    server = queued_response_server(MockResponse(json_body=SUCCESS_ENVELOPE, headers=ANNOUNCES_GZIP), RATIO_CAP_413)
    querier = _querier(server.domain, backoff_factor=0.0)
    _send(querier)

    with pytest.raises(PayloadTooLargeError, match="compression ratio"):
        _send(querier)

    assert len(server.handled_requests) == 3, "the first request, the compressed one and one plain resend"


@pytest.mark.parametrize(
    "rejection, payload",
    [
        pytest.param(SIZE_CAP_413, LARGE_PAYLOAD, id="size_limit"),
        pytest.param(MockResponse(status_code=413, body=b"<html>413</html>"), LARGE_PAYLOAD, id="html_page"),
        pytest.param(RATIO_CAP_413, SMALL_PAYLOAD, id="ratio_limit_on_an_uncompressed_body"),
    ],
)
def test_other_payload_too_large_rejections_are_not_resent(rejection, payload, queued_response_server):
    server = queued_response_server(MockResponse(json_body=SUCCESS_ENVELOPE, headers=ANNOUNCES_GZIP), rejection)
    querier = _querier(server.domain, backoff_factor=0.0)
    _send(querier)

    with pytest.raises(PayloadTooLargeError):
        _send(querier, payload)

    assert len(server.handled_requests) == 2


@pytest.mark.parametrize(
    "header, expected",
    [
        pytest.param("gzip", True, id="gzip"),
        pytest.param("GZIP", True, id="case_insensitive"),
        pytest.param("br, gzip", True, id="in_a_list"),
        pytest.param("gzip;q=0.5", True, id="positive_q"),
        pytest.param("gzip; q=0", False, id="q_zero"),
        pytest.param("gzip;q=nope", False, id="malformed_q"),
        pytest.param("identity", False, id="identity"),
        pytest.param("br, deflate", False, id="other_codings"),
        pytest.param("", False, id="empty"),
        pytest.param(None, False, id="absent"),
    ],
)
def test_reading_the_accept_encoding_header(header, expected):
    headers = CaseInsensitiveDict({} if header is None else {"accept-encoding": header})

    assert _announces_gzip(headers) is expected
