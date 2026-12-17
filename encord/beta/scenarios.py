"""Upload one large scenario file to Encord.

**Early access:** this module may change or be removed without notice.

The file goes straight from the caller to Encord's storage, never through the Encord API:

1. ``POST index/scenarios/uploads`` opens a resumable upload session for a file of the declared size.
2. The file is sent to that session in chunks (:mod:`encord.http.resumable_upload`); a failed chunk resumes from the
   last byte storage committed.
3. ``POST index/scenarios/uploads/{upload_id}/complete`` sends the file's size and CRC32C. Encord checks them against
   the stored file before it accepts the upload.

A state file beside the input file (``<file>.encord-upload.json``) remembers the open session, so a run that dies
part-way through resumes on the next run instead of starting over. It holds the session URL, which grants write
access to this one upload, so it is written readable by its owner only and deleted once Encord accepts the file.
"""

import base64
import logging
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Optional, Tuple, Union
from uuid import UUID

from pydantic import AwareDatetime, BaseModel
from tqdm import tqdm

from encord.exceptions import CloudUploadError, InvalidArgumentsError, ResourceExistsError
from encord.http.constants import RequestsSettings
from encord.http.resumable_upload import (
    DEFAULT_CHUNK_SIZE_BYTES,
    ResumableUploadSessionExpiredError,
    UploadStalledError,
    upload_file_in_chunks,
    validate_chunk_size,
)
from encord.http.v2.api_client import ApiClient
from encord.orm.base_dto import BaseDTO

if TYPE_CHECKING:
    from encord.user_client import EncordUserClient

logger = logging.getLogger(__name__)

SCENARIO_UPLOADS_PATH = "index/scenarios/uploads"
# Encord refuses scenario files over 100 GiB.
MAX_SCENARIO_FILE_BYTES = 100 * 1024**3
STATE_FILE_SUFFIX = ".encord-upload.json"
# A saved session this close to expiry is not resumed: the rest of the upload might not finish in time.
_RESUME_EXPIRY_MARGIN = timedelta(hours=1)
_CHECKSUM_BLOCK_BYTES = 8 * 1024 * 1024


class CreateScenarioUploadPayload(BaseDTO):
    # The file's exact size. Encord's storage then refuses to commit a file of any other length, and a file over the
    # size limit is refused before any byte is sent.
    size_bytes: int


class ScenarioUploadSession(BaseDTO):
    upload_id: UUID
    # Resumable upload URL for Google Cloud Storage. Anyone holding it can write this upload, so it is never logged.
    session_url: str
    expires_at: datetime


class CompleteScenarioUploadPayload(BaseDTO):
    size_bytes: int
    # Base64 of the big-endian 4-byte CRC32C of the whole file.
    crc32c: str


class ScenarioUploadResult(BaseDTO):
    """A scenario file Encord has accepted: its upload id, and the size and CRC32C Encord stored and checked."""

    upload_id: UUID
    size_bytes: int
    crc32c: str


class _UploadState(BaseModel, frozen=True):
    upload_id: UUID
    session_url: str
    expires_at: AwareDatetime
    size_bytes: int
    mtime_ns: int
    crc32c: str


def upload_scenario_file(
    user_client: "EncordUserClient",
    file_path: Union[str, Path],
    *,
    chunk_size_bytes: int = DEFAULT_CHUNK_SIZE_BYTES,
    resume: bool = True,
    show_progress: bool = False,
) -> ScenarioUploadResult:
    """Upload one scenario file to Encord.

    **Early access:** this function may change or be removed without notice.

    The file goes straight to Encord's storage in chunks of ``chunk_size_bytes``; a chunk that fails is retried from
    the last byte storage committed, so a dropped connection costs at most one chunk. Retries go on until two minutes
    have passed since the first failure with no new bytes committed. When every byte is in, Encord
    checks the file's size and CRC32C against what it stored, and the call returns once Encord has accepted the file.

    With ``resume`` (the default), the open upload is remembered in ``<file_path>.encord-upload.json``, readable by its
    owner only, so calling this again for the same unchanged file after a crash continues where the earlier call
    stopped. The state file holds the upload's session URL, which grants write access to that one upload, and is
    deleted once Encord accepts the file.

    Requires the ``google-crc32c`` package: ``pip install 'encord[scenarios]'``. Scenario uploads must be enabled for
    your organization.

    Example:
        >>> from encord.beta.scenarios import upload_scenario_file
        >>> upload_scenario_file(user_client, "scenarios.jsonl.gz", show_progress=True)

    Args:
        user_client: An authenticated :class:`encord.user_client.EncordUserClient`.
        file_path: The scenario file. Do not change it while it uploads.
        chunk_size_bytes: Bytes sent per request: a positive multiple of 256 KiB, 64 MiB by default. Lower it if a
            proxy limits request size or drops long requests.
        resume: Continue an earlier, unfinished upload of the same file, and remember this one in case it stops.
        show_progress: Show a progress bar.

    Returns:
        ScenarioUploadResult: The upload id Encord assigned, and the size and CRC32C it accepted.

    Raises:
        ValueError: The file is empty, over 100 GiB, or ``chunk_size_bytes`` is not a positive multiple of 256 KiB.
        ImportError: ``google-crc32c`` is not installed.
        encord.exceptions.AuthorisationError: Scenario uploads are not enabled for your organization.
        encord.exceptions.CloudUploadError: The upload made no progress for two minutes or Encord has not received
            the whole file yet (call again to resume it), or storage refused the file or it changed while it uploaded
            (call again to start a new upload).
        encord.exceptions.InvalidArgumentsError: The stored file did not match the file's size and checksum, so
            Encord discarded it. Call again to start a new upload.
    """
    return _upload_scenario_file(
        user_client._api_client,
        file_path,
        requests_settings=user_client._config.config.requests_settings,
        chunk_size_bytes=chunk_size_bytes,
        resume=resume,
        show_progress=show_progress,
    )


def _upload_scenario_file(
    api_client: ApiClient,
    file_path: Union[str, Path],
    *,
    requests_settings: RequestsSettings,
    chunk_size_bytes: int = DEFAULT_CHUNK_SIZE_BYTES,
    resume: bool = True,
    show_progress: bool = False,
) -> ScenarioUploadResult:
    path = Path(file_path)
    size_bytes, mtime_ns = _file_identity(path)
    if size_bytes == 0:
        raise ValueError(f"{path} is empty")
    if size_bytes > MAX_SCENARIO_FILE_BYTES:
        raise ValueError(f"{path} is {size_bytes} bytes; scenario files are limited to {MAX_SCENARIO_FILE_BYTES}")
    validate_chunk_size(chunk_size_bytes)

    state_path = path.with_name(path.name + STATE_FILE_SUFFIX)
    state = _load_state(state_path, size_bytes, mtime_ns) if resume else None
    resuming = state is not None
    if state is None:
        state = _start_upload(api_client, path, size_bytes, mtime_ns, state_path if resume else None)
    else:
        logger.info("Resuming scenario upload %s for %s", state.upload_id, path)

    timeout = (requests_settings.connect_timeout, requests_settings.read_timeout)
    try:
        try:
            _send_file(state, path, chunk_size_bytes, resuming, requests_settings, timeout, show_progress)
        except ResumableUploadSessionExpiredError:
            if not resuming:
                raise
            logger.warning("Saved scenario upload session %s has expired; starting a new upload", state.upload_id)
            _delete_state(state_path)
            state = _start_upload(api_client, path, size_bytes, mtime_ns, state_path)
            _send_file(state, path, chunk_size_bytes, False, requests_settings, timeout, show_progress)
    except UploadStalledError:
        # The session is still open: the saved state lets the next call resume it.
        raise
    except CloudUploadError:
        # GCS refused the upload (for example the last chunk's CRC32C did not match) or the session is gone. Resuming
        # would fail the same way, so the next call starts a new upload.
        _delete_state(state_path)
        raise

    if _file_identity(path) != (size_bytes, mtime_ns):
        _delete_state(state_path)
        raise CloudUploadError(f"{path} changed while it was being uploaded; upload it again once it is final")

    try:
        result = api_client.post(
            f"{SCENARIO_UPLOADS_PATH}/{state.upload_id}/complete",
            params=None,
            payload=CompleteScenarioUploadPayload(size_bytes=size_bytes, crc32c=state.crc32c),
            result_type=ScenarioUploadResult,
        )
    except InvalidArgumentsError:
        # Encord found the stored file did not match and discarded it: this session cannot be finished.
        _delete_state(state_path)
        raise
    except ResourceExistsError as e:
        # 409: storage has not committed the whole file yet. The saved session is kept, so calling again resumes it.
        raise CloudUploadError(
            f"Encord has not received all of upload {state.upload_id} yet; call again with resume=True to finish it"
        ) from e
    _delete_state(state_path)
    logger.info("Encord accepted scenario upload %s (%s bytes)", result.upload_id, result.size_bytes)
    return result


def _compute_crc32c(file_path: Union[str, Path]) -> str:
    """Base64 of the big-endian CRC32C of the whole file, the form Encord's storage reports."""
    try:
        import google_crc32c
    except ImportError as e:
        raise ImportError(
            "Scenario uploads need the google-crc32c package. Install it with: pip install 'encord[scenarios]'"
        ) from e

    checksum = google_crc32c.Checksum()
    with open(file_path, "rb") as f:
        while block := f.read(_CHECKSUM_BLOCK_BYTES):
            checksum.update(block)
    return base64.b64encode(checksum.digest()).decode("ascii")


def _start_upload(
    api_client: ApiClient, path: Path, size_bytes: int, mtime_ns: int, state_path: Optional[Path]
) -> _UploadState:
    crc32c = _compute_crc32c(path)
    session = api_client.post(
        SCENARIO_UPLOADS_PATH,
        params=None,
        payload=CreateScenarioUploadPayload(size_bytes=size_bytes),
        result_type=ScenarioUploadSession,
    )
    logger.info("Started scenario upload %s for %s (%s bytes)", session.upload_id, path, size_bytes)
    state = _UploadState(
        upload_id=session.upload_id,
        session_url=session.session_url,
        expires_at=session.expires_at,
        size_bytes=size_bytes,
        mtime_ns=mtime_ns,
        crc32c=crc32c,
    )
    if state_path is not None:
        _save_state(state_path, state)
    return state


def _send_file(
    state: _UploadState,
    path: Path,
    chunk_size_bytes: int,
    resume: bool,
    requests_settings: RequestsSettings,
    timeout: Tuple[float, float],
    show_progress: bool,
) -> None:
    with tqdm(total=state.size_bytes, unit="B", unit_scale=True, unit_divisor=1024, disable=not show_progress) as bar:

        def on_progress(committed: int) -> None:
            bar.n = committed
            bar.refresh()

        upload_file_in_chunks(
            state.session_url,
            path,
            total_size=state.size_bytes,
            crc32c=state.crc32c,
            chunk_size_bytes=chunk_size_bytes,
            resume=resume,
            backoff_factor=requests_settings.backoff_factor,
            timeout=timeout,
            on_progress=on_progress,
        )


def _file_identity(path: Path) -> Tuple[int, int]:
    stat = path.stat()
    return stat.st_size, stat.st_mtime_ns


def _load_state(state_path: Path, size_bytes: int, mtime_ns: int) -> Optional[_UploadState]:
    """The saved session for this exact file, or None if there is none, it is for another version of the file, or it
    expires too soon to finish on."""
    try:
        state = _UploadState.model_validate_json(state_path.read_text())
    except FileNotFoundError:
        return None
    except ValueError as e:
        logger.warning("Ignoring unreadable scenario upload state %s: %s", state_path, e)
        _delete_state(state_path)
        return None
    if (state.size_bytes, state.mtime_ns) != (size_bytes, mtime_ns):
        logger.info("Not resuming: %s has changed since the saved upload started", state_path)
        _delete_state(state_path)
        return None
    if state.expires_at - _RESUME_EXPIRY_MARGIN <= datetime.now(timezone.utc):
        logger.info("Not resuming: the saved upload session expires at %s", state.expires_at.isoformat())
        _delete_state(state_path)
        return None
    return state


def _save_state(state_path: Path, state: _UploadState) -> None:
    # Resuming is an optimization, so a directory that cannot be written to does not stop the upload.
    try:
        fd = os.open(state_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(state.model_dump_json())
    except OSError as e:
        logger.warning(
            "Could not save upload state to %s (%s); this upload cannot be resumed if it stops", state_path, e
        )


def _delete_state(state_path: Path) -> None:
    try:
        state_path.unlink()
    except FileNotFoundError:
        pass
