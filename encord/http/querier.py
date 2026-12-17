import dataclasses
import functools
import gzip
import inspect
import logging
import re
import sys
from contextlib import contextmanager
from typing import Any, Dict, Generator, List, Mapping, Optional, Sequence, Set, Tuple, Type, TypeVar, Union

import requests
import requests.exceptions
from requests import Session
from requests.adapters import HTTPAdapter, Retry

from encord.configs import BaseConfig
from encord.exceptions import (
    PayloadTooLargeError,
    RateLimitExceededError,
    RequestException,
    ResourceNotFoundError,
    ServiceUnavailableError,
)
from encord.http.common import (
    HEADER_AGENT_RUN_TOKEN,
    HEADER_CLOUD_TRACE_CONTEXT,
    RequestContext,
    parse_retry_after,
)
from encord.http.error_utils import check_error_response
from encord.http.query_methods import QueryMethods
from encord.http.request import Request, UIDType
from encord.http.v2.error_utils import SERVICE_UNAVAILABLE_STATUSES
from encord.orm.base_dto import BaseDTO
from encord.orm.formatter import Formatter

if sys.version_info >= (3, 10):
    from meteorjson import loads as _loads_json
else:
    # meteorjson needs Python 3.10+. orjson has no fixed release, but the SDK only calls loads() on bytes
    # from the API, which the memory-safety advisories do not reach, and the standard library is ~3x slower.
    from orjson import loads as _loads_json

logger = logging.getLogger(__name__)

# The server limits how far a large compressed body may inflate. Very repetitive JSON (bitmasks, say)
# can compress past that, so a body this large that compresses more than this ratio is sent as plain
# JSON, leaving a wide margin under the server's limit.
_RATIO_CHECK_MIN_BODY_BYTES = 10 * 1024 * 1024
_MAX_SAFE_COMPRESSION_RATIO = 50

# The server's error message for a body over its compression ratio limit, as opposed to its size limit.
_RATIO_CAP_REJECTION_PREFIX = "Request payload compression ratio exceeds"

# Domains whose `/public` API has said, with `Accept-Encoding: gzip` on its latest response, that it
# decompresses gzip request bodies. Kept for the life of the process, so only the first request to a
# domain goes out uncompressed. See `_remember_gzip_request_support`.
_domains_accepting_gzip_requests: Set[str] = set()


class Querier:
    """Querier for DB get/post requests."""

    T = TypeVar("T")
    PayloadType = Union[None, Dict[str, Any], BaseDTO, Sequence[Dict[str, Any]], Sequence[BaseDTO]]

    def __init__(self, config: BaseConfig, resource_type: Optional[str] = None, resource_id: Optional[str] = None):
        self._config = config
        self.resource_type = resource_type
        self.resource_id = resource_id

    def basic_getter(
        self, response_type: Type[T], uid: UIDType = None, payload: PayloadType = None, retryable=True
    ) -> T:
        """Single DB object getter."""
        request = self._request(
            QueryMethods.GET, self._route(response_type), uid, self._config.read_timeout, payload=payload
        )
        res, context = self._execute(request, retryable=retryable)
        if res:
            return self._parse_response(response_type, res)
        else:
            raise ResourceNotFoundError("Resource not found.", context=context)

    def get_multiple(
        self,
        response_type: Type[T],
        uid: UIDType = None,
        payload: PayloadType = None,
        retryable=True,
        query_type: Optional[Type[Any]] = None,
    ) -> List[T]:
        return self._request_multiple(
            QueryMethods.GET, response_type, uid, payload, retryable=retryable, query_type=query_type
        )

    def post_multiple(
        self, response_type: Type[T], uid: UIDType = None, payload: PayloadType = None, retryable=False
    ) -> List[T]:
        return self._request_multiple(QueryMethods.POST, response_type, uid, payload)

    def put_multiple(
        self, response_type: Type[T], uid: UIDType = None, payload: PayloadType = None, retryable=False
    ) -> List[T]:
        return self._request_multiple(QueryMethods.PUT, response_type, uid, payload)

    def _request_multiple(
        self,
        method: QueryMethods,
        response_type: Type[T],
        uid: UIDType,
        payload: PayloadType = None,
        retryable=False,
        query_type: Optional[Type[Any]] = None,
    ) -> List[T]:
        request = self._request(
            method, self._route(response_type, query_type), uid, self._config.read_timeout, payload=payload
        )
        result, context = self._execute(request, retryable=retryable)

        if result is not None:
            return [self._parse_response(response_type, item) for item in result]
        else:
            raise ResourceNotFoundError(
                f"[{response_type}] not found for query with uid=[{uid}] and payload=[{payload}]",
                context=context,
            )

    @staticmethod
    def _parse_response(response_type: Type[T], item: Dict[str, Any]) -> T:
        if issubclass(response_type, BaseDTO):
            return response_type.from_dict(item)  # type: ignore
        if issubclass(response_type, Formatter):
            return response_type.from_dict(item)  # type: ignore
        elif dataclasses.is_dataclass(response_type):
            return response_type(**item)  # type: ignore
        else:
            return response_type(item)  # type: ignore

    @staticmethod
    def _serialise_payload(payload: PayloadType) -> Union[None, Dict[str, Any], List[Dict[str, Any]]]:
        if isinstance(payload, BaseDTO):
            return payload.to_dict()
        elif isinstance(payload, Sequence) and all(isinstance(x, BaseDTO) for x in payload):
            return [x.to_dict() for x in payload]  # type: ignore
        else:
            return payload  # type: ignore

    def basic_delete(self, query_type: Type[T], uid: UIDType = None, retryable=False):
        """Single DB object getter."""
        request = self._request(
            QueryMethods.DELETE,
            self._route(query_type),
            uid,
            self._config.read_timeout,
        )

        res, _ = self._execute(request, retryable=retryable)
        return res

    def basic_setter(self, query_type: Type[T], uid: UIDType, payload: PayloadType, retryable=False):
        """Single DB object setter."""
        request = self._request(
            QueryMethods.POST,
            self._route(query_type),
            uid,
            self._config.write_timeout,
            payload=payload,
        )

        res, context = self._execute(request, retryable=retryable)

        if res is not None:
            return res
        else:
            raise RequestException(f"Setting {query_type} with uid {uid} failed.", context=context)

    def basic_put(self, query_type, uid, payload: PayloadType, retryable: bool = True, enable_logging: bool = True):
        """Single DB object put request."""
        request = self._request(
            QueryMethods.PUT,
            self._route(query_type),
            uid,
            self._config.write_timeout,
            payload=payload,
        )

        res, context = self._execute(request, retryable=retryable, enable_logging=enable_logging)

        if res:
            return res
        else:
            raise RequestException(f"Setting {query_type} with uid {uid} failed.", context=context)

    def _exception_context(self, request: requests.PreparedRequest) -> RequestContext:
        try:
            domain: Optional[str] = _domain_from_endpoint(self._config.endpoint)
        except Exception:
            domain = None
        try:
            x_cloud_trace_context = request.headers.get(HEADER_CLOUD_TRACE_CONTEXT)
            if x_cloud_trace_context is None:
                return RequestContext(domain=domain)

            x_cloud_trace_context = x_cloud_trace_context.split(";")[0]
            trace_id, span_id = (x_cloud_trace_context.split("/") + [None, None])[:2]
            return RequestContext(trace_id=trace_id, span_id=span_id, domain=domain)
        except Exception:
            return RequestContext(domain=domain)

    @staticmethod
    def _route(default_type: Type[T], query_type: Optional[Type[Any]] = None) -> str:
        """Resolve the backend routing key from a class name.

        By default, the request routes to the handler named after `default_type` (the response
        parse target for read requests, or the object type for writes). Pass `query_type` to
        route elsewhere — e.g. parse a response into a subclass while routing to the base
        class's handler.
        """
        return (query_type or default_type).__name__.lower()

    def _request(
        self,
        method: QueryMethods,
        query_type: str,
        uid: UIDType,
        timeout: int,
        payload: PayloadType = None,
    ):
        request = Request(
            method,
            query_type,
            uid,
            timeout,
            self._config.connect_timeout,
            self._serialise_payload(payload),
        )

        request.headers = self._config.define_headers(
            resource_id=self.resource_id, resource_type=self.resource_type, data=request.data
        )
        return request

    def _execute(self, request: Request, retryable=False, enable_logging: bool = True) -> Tuple[Any, RequestContext]:
        """Execute a request."""
        if enable_logging:
            logger.info("Request: %s", (request.data[:100] + "..") if len(request.data) > 100 else request.data)

        # The body was signed uncompressed when its headers were built, and the server verifies the
        # signature after decompressing it, so compressing it here leaves the signature valid.
        domain = _domain_from_endpoint(self._config.endpoint)
        headers, data = self._encode_body(request, domain)

        # Retries resend this prepared request's body as is, so a retry reuses the compressed bytes.
        req = self._prepare(request, headers, data)
        compressed = req.headers.get("Content-Encoding") == "gzip"

        context = self._exception_context(req)

        timeouts = (request.connect_timeout, request.timeout)

        req_settings = self._config.requests_settings
        with create_new_session(
            max_retries=req_settings.max_retries if retryable else 0,
            backoff_factor=req_settings.backoff_factor,
            connect_retries=req_settings.connection_retries,
        ) as session:
            res = self._send(session, req, timeouts, domain, context)

            if compressed and _is_ratio_cap_rejection(res):
                # The check in `_encode_body` keeps this rare. The server refuses such a body before
                # acting on the request, so sending it again is safe even for a call that is not
                # idempotent. Once, as the signed plain JSON.
                logger.info("Request body compressed too far for the server; resending it uncompressed")
                req = self._prepare(request, request.headers, request.data)
                res = self._send(session, req, timeouts, domain, context)

            # A few rejections reach us as a real HTTP status rather than through the legacy
            # "HTTP 200 with the actual status in the body" envelope, because they happen before
            # the handler that would wrap them: the rate limiter turns the request away, the
            # payload limit trips while the body is still being read. The infrastructure in front
            # of the API answers in its own format too. None of those responses carry an envelope,
            # and need not even be JSON, so translate them from the status alone - before the
            # envelope handling below finds no error in them and reports an unknown one. Retries
            # for both statuses are exhausted by the session's retry policy above, which then
            # hands the last response back to us.
            if res.status_code == requests.codes.too_many_requests:  # pylint: disable=no-member
                raise RateLimitExceededError(retry_after=parse_retry_after(res.headers), context=context)

            if res.status_code == requests.codes.request_entity_too_large:  # pylint: disable=no-member
                # The server names the limit it enforced, which is the useful half of this error,
                # so pass its message on the way the /v2 client does. Rate limiting has no use for
                # one: what the caller needs from a 429 is the delay, not prose.
                raise PayloadTooLargeError(
                    _message_from_non_envelope_body(res)
                    or "Request payload is too large and exceeds the maximum allowed size.",
                    context=context,
                )

            if res.status_code in SERVICE_UNAVAILABLE_STATUSES:
                # The platform is down or restarting: the load balancer answers on its behalf, with
                # an HTML page rather than an envelope. Say so, instead of failing to parse it.
                raise ServiceUnavailableError(status_code=res.status_code, context=context)

            try:
                res_json = _loads_json(res.content)
            except Exception as e:
                raise RequestException(f"Error parsing JSON response: {res.text.strip()}", context=context) from e

        # pylint: disable-next=no-member
        if res_json.get("status") != requests.codes.ok:
            response = res_json.get("response")
            extra_payload = res_json.get("payload")
            check_error_response(response, context, extra_payload)

        return res_json.get("response"), context

    def _prepare(
        self, request: Request, headers: Optional[Dict[str, Any]], data: Union[str, bytes]
    ) -> requests.PreparedRequest:
        return requests.Request(
            method=str(request.http_method),
            url=self._config.endpoint,
            headers=headers,
            data=data,
        ).prepare()

    @staticmethod
    def _send(
        session: Session,
        req: requests.PreparedRequest,
        timeouts: Tuple[int, int],
        domain: str,
        context: RequestContext,
    ) -> requests.Response:
        try:
            # Session.send on a prepared request bypasses merge_environment_settings,
            # so apply it ourselves — otherwise REQUESTS_CA_BUNDLE et al. are ignored.
            # https://requests.readthedocs.io/en/latest/user/advanced/#prepared-requests
            settings = session.merge_environment_settings(req.url, {}, None, None, None)
            res = session.send(req, timeout=timeouts, **settings)
        except Exception as e:
            raise RequestException(f"Request session.send failed {req.method=} {req.url=}", context=context) from e

        _remember_gzip_request_support(domain, res)
        return res

    def _encode_body(self, request: Request, domain: str) -> Tuple[Optional[Dict[str, Any]], Union[str, bytes]]:
        """The headers and body to send: gzip-compressed when worth it and the server accepts it, else as built."""
        settings = self._config.requests_settings
        if not settings.compress_request_bodies or domain not in _domains_accepting_gzip_requests:
            return request.headers, request.data

        body = request.data.encode("utf-8")
        if len(body) <= settings.compression_threshold_bytes:
            return request.headers, request.data

        compressed = gzip.compress(body, compresslevel=settings.compression_level, mtime=0)
        if len(body) > _RATIO_CHECK_MIN_BODY_BYTES and len(body) > _MAX_SAFE_COMPRESSION_RATIO * len(compressed):
            logger.debug(
                "Sending request body uncompressed: %d bytes compress to %d, past the accepted ratio",
                len(body),
                len(compressed),
            )
            return request.headers, request.data

        logger.debug("Compressed request body from %d to %d bytes", len(body), len(compressed))
        return {**(request.headers or {}), "Content-Encoding": "gzip"}, compressed


@functools.lru_cache(maxsize=1)
def _retry_supports_backoff_jitter() -> bool:
    # ``backoff_jitter`` was only added to urllib3's ``Retry`` in urllib3 2.0. ``requests`` still
    # allows urllib3 1.x, so we must not forward it there or every request raises ``TypeError``.
    return "backoff_jitter" in inspect.signature(Retry.__init__).parameters


class _EncordSession(Session):
    """A Session that keeps the agent run token on Encord's requests when following redirects.

    requests already drops ``Authorization`` when a redirect leaves the original host (or downgrades https to http),
    but carries every other header along. The agent run token is meant for Encord, so it is dropped on the same
    redirects.
    """

    def rebuild_auth(self, prepared_request: requests.PreparedRequest, response: requests.Response) -> None:
        if response.request.url and self.should_strip_auth(response.request.url, prepared_request.url or ""):
            prepared_request.headers.pop(HEADER_AGENT_RUN_TOKEN, None)
        super().rebuild_auth(prepared_request, response)


@contextmanager
def create_new_session(
    max_retries: Optional[int], backoff_factor: float, connect_retries: int, backoff_jitter: float = 0.0
) -> Generator[Session, None, None]:
    # ``backoff_jitter`` only exists on urllib3 >= 2.0, so forward it only when supported.
    retry_extra_args: Dict[str, Any] = {"backoff_jitter": backoff_jitter} if _retry_supports_backoff_jitter() else {}
    retry_policy = Retry(
        connect=connect_retries,
        read=max_retries,
        status=max_retries,  # type: ignore
        other=max_retries,  # type: ignore
        allowed_methods=["POST", "PUT", "GET"],  # type: ignore  # post is there since we use it for idempotent ops too.
        status_forcelist=[413, 429, 500, 502, 503],
        backoff_factor=backoff_factor,
        raise_on_status=False,
        **retry_extra_args,
    )

    with _EncordSession() as session:
        session.mount("http://", HTTPAdapter(max_retries=retry_policy))
        session.mount("https://", HTTPAdapter(max_retries=retry_policy))

        yield session


def _domain_from_endpoint(endpoint: str) -> str:
    return re.sub(r"(https?://[^/]+/).*", r"\1", endpoint)


def _remember_gzip_request_support(domain: str, res: requests.Response) -> None:
    """Record whether `domain` accepts gzip request bodies, from the `Accept-Encoding` header on `res`.

    A server that accepts gzip request bodies sends `Accept-Encoding: gzip` on its `/public`
    responses, error responses included. A response without it means the server does not accept
    them, so stop compressing, unless it is a 5xx: those say nothing either way, so they never take
    support away.
    """
    if _announces_gzip(res.headers):
        _domains_accepting_gzip_requests.add(domain)
    elif res.status_code < 500:
        _domains_accepting_gzip_requests.discard(domain)


def _announces_gzip(headers: Mapping[str, str]) -> bool:
    """Whether an `Accept-Encoding` header (RFC 9110, section 12.5.3) accepts the gzip coding."""
    for coding in headers.get("Accept-Encoding", "").split(","):
        name, _, params = coding.partition(";")
        if name.strip().lower() != "gzip":
            continue

        for param in params.split(";"):
            key, _, value = param.partition("=")
            if key.strip().lower() == "q":
                try:
                    return float(value.strip()) > 0
                except ValueError:
                    return False
        return True

    return False


def _is_ratio_cap_rejection(res: requests.Response) -> bool:
    """Whether `res` is the server's 413 for a gzip body over its compression ratio limit.

    Only that one: any other 413, such as a body over the size limit, would be refused uncompressed
    too.
    """
    if res.status_code != requests.codes.request_entity_too_large:  # pylint: disable=no-member
        return False
    message = _message_from_non_envelope_body(res)
    return message is not None and message.startswith(_RATIO_CAP_REJECTION_PREFIX)


def _message_from_non_envelope_body(res: requests.Response) -> Optional[str]:
    """The server's own message from a response that bypassed the legacy envelope.

    Those come either from a handler answering before the envelope wrapper, as FastAPI's `detail`,
    or from the API's own `message`. Anything else - an HTML error page from the infrastructure in
    front of the API - has no message to give, hence the `None`.
    """
    try:
        body = _loads_json(res.content)
    except Exception:
        return None

    if not isinstance(body, dict):
        return None

    message = body.get("message") or body.get("detail")
    return message if isinstance(message, str) else None
