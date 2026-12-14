"""---
title: "Constants"
slug: "sdk-ref-constants"
hidden: false
metadata:
  title: "Constants"
  description: "Encord SDK Constants."
category: "64e481b57b6027003f20aaa0"
---
"""

from dataclasses import dataclass
from typing import Callable, Optional

DEFAULT_CONNECTION_RETRIES = 3
DEFAULT_MAX_RETRIES = 3
DEFAULT_BACKOFF_FACTOR = 1.5

DEFAULT_READ_TIMEOUT = 180  # In seconds
DEFAULT_WRITE_TIMEOUT = 180  # In seconds
DEFAULT_CONNECT_TIMEOUT = 180  # In seconds

DEFAULT_COMPRESSION_THRESHOLD_BYTES = 256 * 1024
# Level 3 balances size against CPU time for label JSON: once upload time is counted, levels 1-3 cost
# about the same end to end.
DEFAULT_COMPRESSION_LEVEL = 3


@dataclass
class RequestsSettings:
    """The settings for all outgoing network requests. These apply for each individual request."""

    max_retries: int = DEFAULT_MAX_RETRIES
    """Number of allowed retries when a request is sent. It only affects idempotent retryable requests."""

    backoff_factor: float = DEFAULT_BACKOFF_FACTOR
    """With each retry, there will be a sleep of backoff_factor * (2 ** (retry_number - 1) )"""

    connection_retries: int = DEFAULT_CONNECTION_RETRIES
    """Number of allowed retries to establish TCP connection when a request is sent."""

    connect_timeout: int = DEFAULT_CONNECT_TIMEOUT
    """Maximum number of seconds from connection establishment to the first byte of response received"""

    read_timeout: int = DEFAULT_READ_TIMEOUT
    """Maximum number of seconds to obtain full response"""

    write_timeout: int = DEFAULT_WRITE_TIMEOUT
    """Maximum number of seconds to send request payload"""

    trace_id_provider: Optional[Callable[[], str]] = None
    """Function that supplies trace id for every request issued by the library. Random if not provided."""

    agent_run_token_provider: Optional[Callable[[], Optional[str]]] = None
    """Function that supplies the agent run token for every request issued by the library, sent as the
    ``X-Encord-Agent-Run-Token`` header. An agent sets it to the token Encord sent with the run it is handling, so the
    changes it makes can be attributed to that run. Called for each request, so a client shared across runs sends the
    current run's token; no header is sent when it is not set or returns None or an empty string."""

    compress_request_bodies: bool = True
    """Whether to gzip-compress large request bodies sent to the legacy ``/public`` API. A body is compressed only
    when it is larger than ``compression_threshold_bytes`` and the server has announced, with an
    ``Accept-Encoding: gzip`` response header, that it accepts compressed bodies; until then bodies are sent as plain
    JSON. Set to False to always send plain JSON, for example behind a proxy that rewrites request bodies."""

    compression_threshold_bytes: int = DEFAULT_COMPRESSION_THRESHOLD_BYTES
    """Request bodies larger than this many bytes are gzip-compressed when ``compress_request_bodies`` is enabled.
    Smaller bodies gain little from compression and are always sent as plain JSON."""

    compression_level: int = DEFAULT_COMPRESSION_LEVEL
    """The gzip level, from 1 to 9, used when ``compress_request_bodies`` compresses a request body. Higher levels
    make the body smaller at the cost of more CPU time; the server accepts any level."""

    def __post_init__(self) -> None:
        # Checked here so a bad value fails where it is set, not in the middle of a later request.
        if isinstance(self.compression_level, bool) or not isinstance(self.compression_level, int):
            raise TypeError(f"compression_level must be an int from 1 to 9, got {self.compression_level!r}")
        if not 1 <= self.compression_level <= 9:
            raise ValueError(f"compression_level must be from 1 to 9, got {self.compression_level}")


DEFAULT_REQUESTS_SETTINGS = RequestsSettings()
