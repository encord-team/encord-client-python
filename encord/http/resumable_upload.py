"""Resumable uploads, in chunks, to a Google Cloud Storage resumable session URL.

The session URL is the only credential: each chunk is a separate ``PUT`` to it, so a request-size limit or idle timeout
on the caller's network applies to one chunk, not to the whole file. After a failed chunk the upload asks GCS how many
bytes it has committed and carries on from there, so a dropped connection costs at most one chunk.

Protocol: https://cloud.google.com/storage/docs/performing-resumable-uploads
"""

import logging
import re
import time
from pathlib import Path
from typing import Any, Callable, Optional, Tuple, Union

import requests

from encord.exceptions import CloudUploadError

logger = logging.getLogger(__name__)

# GCS needs every chunk but the last to be a multiple of 256 KiB.
GCS_CHUNK_ALIGNMENT = 256 * 1024
DEFAULT_CHUNK_SIZE_BYTES = 64 * 1024 * 1024
# A failing upload keeps retrying until this long has passed since the first failure with no new bytes committed.
DEFAULT_MAX_STALL_SECONDS = 120.0
_MAX_RETRY_DELAY_SECONDS = 30.0

_STATUS_RESUME_INCOMPLETE = 308
_STATUSES_SESSION_GONE = frozenset({404, 410})
_STATUSES_RETRYABLE = frozenset({408, 429, 500, 502, 503, 504})
_COMMITTED_RANGE = re.compile(r"^bytes=0-(\d+)$")


class ResumableUploadSessionExpiredError(CloudUploadError):
    """GCS no longer knows the upload session: it expired or was cancelled. Start a new upload."""


class UploadStalledError(CloudUploadError):
    """The upload made no progress within the retry window. The session is still open, so it can be resumed."""


def validate_chunk_size(chunk_size_bytes: int) -> None:
    if chunk_size_bytes <= 0 or chunk_size_bytes % GCS_CHUNK_ALIGNMENT != 0:
        raise ValueError(
            f"chunk_size_bytes must be a positive multiple of {GCS_CHUNK_ALIGNMENT} bytes (256 KiB); "
            f"got {chunk_size_bytes}"
        )


def upload_file_in_chunks(
    session_url: str,
    file_path: Union[str, Path],
    *,
    total_size: int,
    crc32c: Optional[str] = None,
    chunk_size_bytes: int = DEFAULT_CHUNK_SIZE_BYTES,
    resume: bool = False,
    backoff_factor: float,
    max_stall_seconds: float = DEFAULT_MAX_STALL_SECONDS,
    timeout: Tuple[float, float],
    on_progress: Optional[Callable[[int], None]] = None,
    http_session: Optional[requests.Session] = None,
) -> None:
    """Upload ``file_path`` to the resumable session ``session_url`` in chunks of ``chunk_size_bytes``.

    With ``resume``, first asks GCS how much of the file it already holds and starts after it. After a connection
    error or a status worth retrying, the upload waits (doubling the wait each time, up to 30s), asks GCS how many
    bytes it has committed, and carries on from there. It gives up once ``max_stall_seconds`` have passed since the first failure
    with no new bytes committed; any progress resets that clock. ``on_progress`` receives the number of bytes
    committed so far. ``crc32c`` (base64 of the big-endian CRC32C of the whole file) is sent with the last chunk, so
    GCS refuses to finalize an object whose bytes do not match it.

    Raises:
        ResumableUploadSessionExpiredError: The session no longer exists.
        UploadStalledError: The upload made no progress for ``max_stall_seconds``.
        CloudUploadError: GCS refused a chunk.
    """
    validate_chunk_size(chunk_size_bytes)
    owns_session = http_session is None
    session = http_session or requests.Session()
    backoff = _StallBackoff(backoff_factor, max_stall_seconds)
    offset = 0
    # Whether ``offset`` is what GCS has committed. After a failure it is not, so GCS is asked before the next chunk.
    offset_known = not resume
    try:
        with open(file_path, "rb") as f:
            while True:
                try:
                    if not offset_known:
                        committed = _query_committed_bytes(session, session_url, total_size, timeout)
                        if committed > offset:
                            backoff.reset()
                        offset, offset_known = committed, True
                        if on_progress is not None:
                            on_progress(offset)
                    if offset >= total_size:
                        return
                    f.seek(offset)
                    chunk = f.read(chunk_size_bytes)
                    if not chunk:
                        raise CloudUploadError(
                            f"{file_path} ended at {offset} bytes, before the {total_size} bytes declared for this upload"
                        )
                    new_offset = _put_chunk(session, session_url, chunk, offset, total_size, timeout, crc32c)
                    if new_offset <= offset:
                        raise _RetryableUploadError("GCS committed none of the chunk")
                except _RetryableUploadError as e:
                    offset_known = False
                    backoff.wait(f"Uploading at byte {offset}", e)
                    continue
                backoff.reset()
                offset = new_offset
                if on_progress is not None:
                    on_progress(offset)
    finally:
        if owns_session:
            session.close()


class _RetryableUploadError(Exception):
    pass


class _StallBackoff:
    """Waits between retries that double each time, giving up after ``max_stall_seconds`` without progress."""

    def __init__(self, backoff_factor: float, max_stall_seconds: float) -> None:
        self._backoff_factor = backoff_factor
        self._max_stall_seconds = max_stall_seconds
        self._failures = 0
        self._first_failure_at = 0.0

    def reset(self) -> None:
        self._failures = 0

    def wait(self, what: str, error: _RetryableUploadError) -> None:
        now = time.monotonic()
        if self._failures == 0:
            self._first_failure_at = now
        self._failures += 1
        stalled = now - self._first_failure_at
        remaining = self._max_stall_seconds - stalled
        if remaining <= 0:
            # No chaining: errors here must never carry the session URL, and ``error`` is already URL-free.
            raise UploadStalledError(
                f"{what} made no progress for {stalled:.0f}s ({self._failures} failures in a row): {error}"
            ) from None
        delay = min(self._backoff_factor * 2 ** (self._failures - 1), _MAX_RETRY_DELAY_SECONDS, remaining)
        logger.warning("%s failed (%s); retrying in %.1fs", what, error, delay)
        time.sleep(delay)


def _put_chunk(
    session: requests.Session,
    session_url: str,
    chunk: bytes,
    offset: int,
    total_size: int,
    timeout: Tuple[float, float],
    crc32c: Optional[str],
) -> int:
    """Send one chunk; return the number of bytes GCS has committed afterwards."""
    last_byte = offset + len(chunk) - 1
    headers = {"Content-Range": f"bytes {offset}-{last_byte}/{total_size}"}
    if crc32c is not None and last_byte == total_size - 1:
        headers["X-Goog-Hash"] = f"crc32c={crc32c}"
    res = _put(session, session_url, data=chunk, headers=headers, timeout=timeout)
    return _committed_bytes_from_response(res, total_size)


def _query_committed_bytes(
    session: requests.Session, session_url: str, total_size: int, timeout: Tuple[float, float]
) -> int:
    """Ask GCS how many bytes of the upload it has committed (``total_size`` once the upload is finished)."""
    res = _put(session, session_url, headers={"Content-Range": f"bytes */{total_size}"}, timeout=timeout)
    return _committed_bytes_from_response(res, total_size)


def _put(session: requests.Session, session_url: str, **kwargs: Any) -> requests.Response:
    """``session.put``, with a failure reported by exception type only.

    ``requests`` puts the request URL in its exception messages, and the session URL is a write credential. So the
    message is dropped, and the error is raised outside the ``except`` block so the original is not chained either.
    """
    try:
        return session.put(session_url, **kwargs)
    except requests.RequestException as e:
        error_type = type(e).__name__
    raise _RetryableUploadError(error_type)


def _committed_bytes_from_response(res: requests.Response, total_size: int) -> int:
    if res.status_code in (200, 201):
        return total_size
    if res.status_code == _STATUS_RESUME_INCOMPLETE:
        # No Range header means GCS has committed nothing yet.
        committed = res.headers.get("Range")
        if committed is None:
            return 0
        match = _COMMITTED_RANGE.match(committed.strip())
        if match is None:
            raise CloudUploadError(f"GCS sent an unexpected Range header: {committed!r}")
        return int(match.group(1)) + 1
    if res.status_code in _STATUSES_SESSION_GONE:
        raise ResumableUploadSessionExpiredError(
            f"The upload session no longer exists (HTTP {res.status_code}); start a new upload"
        )
    if res.status_code in _STATUSES_RETRYABLE:
        raise _RetryableUploadError(f"HTTP {res.status_code}")
    # The session URL is a credential, so the error names the status and body but never the URL.
    raise CloudUploadError(f"GCS refused the upload (HTTP {res.status_code}): {res.text[:500]}")
