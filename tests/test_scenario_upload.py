import base64
import json
import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Set
from unittest.mock import MagicMock, patch

import google_crc32c
import pytest
import requests

from encord.beta.scenarios import (
    STATE_FILE_SUFFIX,
    CompleteScenarioUploadPayload,
    CreateScenarioUploadPayload,
    ScenarioUploadResult,
    ScenarioUploadSession,
    _compute_crc32c,
    _upload_scenario_file,
    upload_scenario_file,
)
from encord.exceptions import CloudUploadError, InvalidArgumentsError, ResourceExistsError
from encord.http.constants import RequestsSettings
from encord.http.resumable_upload import (
    GCS_CHUNK_ALIGNMENT,
    UploadStalledError,
    upload_file_in_chunks,
    validate_chunk_size,
)

CHUNK = GCS_CHUNK_ALIGNMENT
SESSION_URL = "https://storage.googleapis.com/upload/storage/v1/b/bucket/o?uploadType=resumable&upload_id=abc"
SETTINGS = RequestsSettings(backoff_factor=1.5)


class FakeClock:
    """Stands in for the ``time`` module in the uploader: ``sleep`` advances ``monotonic`` instead of waiting."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: List[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


@pytest.fixture(autouse=True)
def clock() -> Iterator[FakeClock]:
    fake = FakeClock()
    with patch("encord.http.resumable_upload.time", fake):
        yield fake


class FakeGcsSession:
    """A GCS resumable upload session: commits chunks in order and answers status queries like GCS does."""

    def __init__(self, total: int, *, committed: int = 0, drop_calls: Optional[Set[int]] = None) -> None:
        self.total = total
        self.committed = committed
        self.received = bytearray()
        self.content_ranges: List[str] = []
        self.hashes: List[Optional[str]] = []
        self.drop_calls = drop_calls or set()
        self.gone = False

    def put(self, url: str, data: Optional[bytes] = None, headers: Optional[Dict[str, str]] = None, timeout=None):
        assert url == SESSION_URL
        assert headers is not None
        content_range = headers["Content-Range"]
        self.content_ranges.append(content_range)
        self.hashes.append(headers.get("X-Goog-Hash"))
        if len(self.content_ranges) in self.drop_calls:
            # Like urllib3's MaxRetryError, the message names the URL, which is a credential.
            raise requests.ConnectionError(f"Max retries exceeded with url: {SESSION_URL} (connection reset)")
        if self.gone:
            return self._response(404)
        if content_range != f"bytes */{self.total}":
            match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", content_range)
            assert match is not None
            start, end, total = (int(g) for g in match.groups())
            assert total == self.total
            assert start == self.committed, "a chunk must start at the first byte GCS has not committed"
            assert data is not None and len(data) == end - start + 1
            if end + 1 < total:
                assert len(data) % CHUNK == 0, "every chunk but the last must be a multiple of 256 KiB"
            self.received += data
            self.committed = end + 1
            sent_hash = headers.get("X-Goog-Hash")
            if sent_hash is not None:
                assert self.committed == total, "only the last chunk carries the file's checksum"
                if sent_hash != f"crc32c={_crc32c(bytes(self.received))}":
                    return self._response(400)
        return self._status()

    def _status(self) -> MagicMock:
        if self.committed == self.total:
            return self._response(200)
        headers = {"Range": f"bytes=0-{self.committed - 1}"} if self.committed else {}
        return self._response(308, headers)

    @staticmethod
    def _response(status: int, headers: Optional[Dict[str, str]] = None) -> MagicMock:
        res = MagicMock(spec=requests.Response)
        res.status_code = status
        res.headers = headers or {}
        res.text = ""
        return res

    def close(self) -> None:
        pass


def _write_file(tmp_path: Path, size: int) -> Path:
    path = tmp_path / "scenarios.jsonl.gz"
    path.write_bytes(os.urandom(size))
    return path


def _crc32c(data: bytes) -> str:
    return base64.b64encode(google_crc32c.Checksum(data).digest()).decode("ascii")


def _api_client(upload_id: uuid.UUID, *, complete_error: Optional[Exception] = None) -> MagicMock:
    api_client = MagicMock()

    def post(path, *, params, payload, result_type):
        if path == "index/scenarios/uploads":
            return ScenarioUploadSession(
                upload_id=upload_id,
                session_url=SESSION_URL,
                expires_at=datetime.now(timezone.utc) + timedelta(days=7),
            )
        assert path == f"index/scenarios/uploads/{upload_id}/complete"
        if complete_error is not None:
            raise complete_error
        return ScenarioUploadResult(upload_id=upload_id, size_bytes=payload.size_bytes, crc32c=payload.crc32c)

    api_client.post.side_effect = post
    return api_client


def test_crc32c_matches_the_standard_check_value(tmp_path: Path) -> None:
    path = tmp_path / "check"
    path.write_bytes(b"123456789")
    # CRC32C("123456789") = 0xE3069283, sent big-endian and base64-encoded as GCS reports it.
    assert _compute_crc32c(path) == base64.b64encode(bytes.fromhex("e3069283")).decode("ascii")


def test_payloads_use_the_api_field_names() -> None:
    assert CreateScenarioUploadPayload(size_bytes=42).to_dict() == {"sizeBytes": 42}
    # The API camel-cases `crc32c` as `crc32C`, like every field here (see cord-backend's openapi-public.json).
    assert CompleteScenarioUploadPayload(size_bytes=42, crc32c="4waSgw==").to_dict() == {
        "sizeBytes": 42,
        "crc32C": "4waSgw==",
    }
    assert (
        ScenarioUploadResult.from_dict(
            {"uploadId": "0193a1b2-0000-7000-8000-000000000000", "sizeBytes": 42, "crc32C": "4waSgw=="}
        ).crc32c
        == "4waSgw=="
    )


def test_gcs_refuses_a_last_chunk_whose_checksum_does_not_match(tmp_path: Path) -> None:
    size = CHUNK + 10
    path = _write_file(tmp_path, size)
    gcs = FakeGcsSession(size)

    with pytest.raises(CloudUploadError, match="HTTP 400"):
        upload_file_in_chunks(
            SESSION_URL,
            path,
            total_size=size,
            crc32c=_crc32c(b"not the file"),
            chunk_size_bytes=CHUNK,
            backoff_factor=0,
            timeout=(1, 1),
            http_session=gcs,  # type: ignore[arg-type]
        )


@pytest.mark.parametrize("chunk_size", [0, -CHUNK, CHUNK + 1, 1000])
def test_chunk_size_must_be_a_multiple_of_256_kib(chunk_size: int) -> None:
    with pytest.raises(ValueError, match="multiple of 262144"):
        validate_chunk_size(chunk_size)


def test_uploads_in_chunks_then_completes_with_size_and_checksum(tmp_path: Path) -> None:
    size = 2 * CHUNK + 1234
    path = _write_file(tmp_path, size)
    gcs = FakeGcsSession(size)
    upload_id = uuid.uuid4()
    api_client = _api_client(upload_id)

    with patch("encord.http.resumable_upload.requests.Session", return_value=gcs):
        result = _upload_scenario_file(api_client, path, requests_settings=SETTINGS, chunk_size_bytes=CHUNK)

    assert bytes(gcs.received) == path.read_bytes()
    assert gcs.content_ranges == [
        f"bytes 0-{CHUNK - 1}/{size}",
        f"bytes {CHUNK}-{2 * CHUNK - 1}/{size}",
        f"bytes {2 * CHUNK}-{size - 1}/{size}",
    ]
    assert gcs.hashes == [None, None, f"crc32c={_crc32c(path.read_bytes())}"]
    create_call, complete_call = api_client.post.call_args_list
    assert create_call.kwargs["payload"] == CreateScenarioUploadPayload(size_bytes=size)
    assert complete_call.kwargs["payload"] == CompleteScenarioUploadPayload(
        size_bytes=size, crc32c=_crc32c(path.read_bytes())
    )
    assert result.upload_id == upload_id
    assert not (tmp_path / f"{path.name}{STATE_FILE_SUFFIX}").exists()


def test_a_dropped_chunk_resumes_from_the_bytes_gcs_committed(tmp_path: Path) -> None:
    size = 3 * CHUNK
    path = _write_file(tmp_path, size)
    gcs = FakeGcsSession(size, drop_calls={2})

    with patch("encord.http.resumable_upload.requests.Session", return_value=gcs):
        _upload_scenario_file(_api_client(uuid.uuid4()), path, requests_settings=SETTINGS, chunk_size_bytes=CHUNK)

    assert bytes(gcs.received) == path.read_bytes()
    # Chunk 2 dropped, then a status query, then chunk 2 again from the committed offset.
    assert gcs.content_ranges[1:4] == [
        f"bytes {CHUNK}-{2 * CHUNK - 1}/{size}",
        f"bytes */{size}",
        f"bytes {CHUNK}-{2 * CHUNK - 1}/{size}",
    ]


def test_gives_up_after_two_minutes_without_progress(tmp_path: Path, clock: FakeClock) -> None:
    size = 2 * CHUNK
    path = _write_file(tmp_path, size)
    gcs = FakeGcsSession(size, drop_calls=set(range(1, 1000)))

    with pytest.raises(UploadStalledError, match="made no progress for 120s"):
        upload_file_in_chunks(
            SESSION_URL,
            path,
            total_size=size,
            chunk_size_bytes=CHUNK,
            backoff_factor=1.5,
            timeout=(1, 1),
            http_session=gcs,  # type: ignore[arg-type]
        )

    # Backoff doubles up to a 30s cap, and the last wait is cut short so the final attempt lands on the deadline.
    assert clock.sleeps == [1.5, 3, 6, 12, 24, 30, 30, 13.5]
    assert clock.now == 120


def test_progress_resets_the_two_minute_clock(tmp_path: Path, clock: FakeClock) -> None:
    size = 3 * CHUNK
    path = _write_file(tmp_path, size)
    # The first two chunks each fail seven times in a row (106.5s of backoff) before a status query and the chunk go
    # through: together well over two minutes, but never two minutes without progress.
    drops = set(range(1, 8)) | set(range(10, 17))
    gcs = FakeGcsSession(size, drop_calls=drops)

    upload_file_in_chunks(
        SESSION_URL,
        path,
        total_size=size,
        chunk_size_bytes=CHUNK,
        backoff_factor=1.5,
        timeout=(1, 1),
        http_session=gcs,  # type: ignore[arg-type]
    )

    assert bytes(gcs.received) == path.read_bytes()
    assert clock.now > 120


def test_a_later_run_resumes_the_saved_session_without_starting_a_new_one(tmp_path: Path) -> None:
    size = 3 * CHUNK
    path = _write_file(tmp_path, size)
    upload_id = uuid.uuid4()
    state_path = tmp_path / f"{path.name}{STATE_FILE_SUFFIX}"
    stat = path.stat()
    state_path.write_text(
        json.dumps(
            {
                "upload_id": str(upload_id),
                "session_url": SESSION_URL,
                "expires_at": (datetime.now(timezone.utc) + timedelta(days=6)).isoformat(),
                "size_bytes": size,
                "mtime_ns": stat.st_mtime_ns,
                "crc32c": _crc32c(path.read_bytes()),
            }
        )
    )
    gcs = FakeGcsSession(size, committed=CHUNK)
    gcs.received += path.read_bytes()[:CHUNK]
    api_client = _api_client(upload_id)

    with patch("encord.http.resumable_upload.requests.Session", return_value=gcs):
        _upload_scenario_file(api_client, path, requests_settings=SETTINGS, chunk_size_bytes=CHUNK)

    assert gcs.content_ranges[0] == f"bytes */{size}"
    assert gcs.content_ranges[1] == f"bytes {CHUNK}-{2 * CHUNK - 1}/{size}"
    assert bytes(gcs.received) == path.read_bytes()
    assert [c.args[0] for c in api_client.post.call_args_list] == [f"index/scenarios/uploads/{upload_id}/complete"]
    assert not state_path.exists()


def test_an_expired_saved_session_starts_a_new_upload(tmp_path: Path) -> None:
    size = CHUNK + 10
    path = _write_file(tmp_path, size)
    old_id, new_id = uuid.uuid4(), uuid.uuid4()
    state_path = tmp_path / f"{path.name}{STATE_FILE_SUFFIX}"
    state_path.write_text(
        json.dumps(
            {
                "upload_id": str(old_id),
                "session_url": SESSION_URL,
                "expires_at": (datetime.now(timezone.utc) + timedelta(days=6)).isoformat(),
                "size_bytes": size,
                "mtime_ns": path.stat().st_mtime_ns,
                "crc32c": _crc32c(path.read_bytes()),
            }
        )
    )
    expired, fresh = FakeGcsSession(size), FakeGcsSession(size)
    expired.gone = True
    api_client = _api_client(new_id)

    with patch("encord.http.resumable_upload.requests.Session", side_effect=[expired, fresh]):
        result = _upload_scenario_file(api_client, path, requests_settings=SETTINGS, chunk_size_bytes=CHUNK)

    assert result.upload_id == new_id
    assert bytes(fresh.received) == path.read_bytes()
    assert not state_path.exists()


def test_the_state_file_is_private_and_removed_when_encord_rejects_the_file(tmp_path: Path) -> None:
    size = CHUNK
    path = _write_file(tmp_path, size)
    state_path = tmp_path / f"{path.name}{STATE_FILE_SUFFIX}"
    modes: List[int] = []
    gcs = FakeGcsSession(size)
    original_put = gcs.put

    def put_and_check_state(*args, **kwargs):
        modes.append(state_path.stat().st_mode & 0o777)
        return original_put(*args, **kwargs)

    gcs.put = put_and_check_state  # type: ignore[method-assign]
    api_client = _api_client(uuid.uuid4(), complete_error=InvalidArgumentsError("checksum mismatch"))

    with patch("encord.http.resumable_upload.requests.Session", return_value=gcs):
        with pytest.raises(InvalidArgumentsError):
            _upload_scenario_file(api_client, path, requests_settings=SETTINGS, chunk_size_bytes=CHUNK)

    assert modes and set(modes) == {0o600}
    assert not state_path.exists()


def test_empty_files_are_refused(tmp_path: Path) -> None:
    path = tmp_path / "empty.jsonl.gz"
    path.write_bytes(b"")
    with pytest.raises(ValueError, match="is empty"):
        _upload_scenario_file(MagicMock(), path, requests_settings=SETTINGS)


def test_public_function_uses_the_user_clients_api_client_and_settings(tmp_path: Path) -> None:
    user_client = MagicMock()
    path = tmp_path / "scenarios.jsonl.gz"

    with patch("encord.beta.scenarios._upload_scenario_file") as upload:
        upload_scenario_file(user_client, path, chunk_size_bytes=CHUNK, show_progress=True)

    upload.assert_called_once_with(
        user_client._api_client,
        path,
        requests_settings=user_client._config.config.requests_settings,
        chunk_size_bytes=CHUNK,
        resume=True,
        show_progress=True,
    )


def test_an_unfinished_upload_at_complete_keeps_the_session_for_a_rerun(tmp_path: Path) -> None:
    path = _write_file(tmp_path, CHUNK)
    gcs = FakeGcsSession(CHUNK)
    api_client = _api_client(uuid.uuid4(), complete_error=ResourceExistsError("not committed"))

    with patch("encord.http.resumable_upload.requests.Session", return_value=gcs):
        with pytest.raises(CloudUploadError, match="call again with resume=True"):
            _upload_scenario_file(api_client, path, requests_settings=SETTINGS, chunk_size_bytes=CHUNK)

    assert (tmp_path / f"{path.name}{STATE_FILE_SUFFIX}").exists()


def _exception_chain(error: Optional[BaseException]) -> List[BaseException]:
    chain: List[BaseException] = []
    while error is not None and error not in chain:
        chain.append(error)
        error = error.__cause__ or error.__context__
    return chain


def test_the_session_url_never_reaches_logs_or_errors(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    size = 2 * CHUNK
    path = _write_file(tmp_path, size)
    gcs = FakeGcsSession(size, drop_calls=set(range(1, 1000)))

    with patch("encord.http.resumable_upload.requests.Session", return_value=gcs):
        with pytest.raises(UploadStalledError) as raised:
            _upload_scenario_file(_api_client(uuid.uuid4()), path, requests_settings=SETTINGS, chunk_size_bytes=CHUNK)

    assert "ConnectionError" in caplog.text
    assert "upload_id=abc" not in caplog.text
    for error in _exception_chain(raised.value):
        assert "upload_id=abc" not in str(error)


def test_a_stalled_upload_keeps_its_state_so_the_next_call_resumes(tmp_path: Path) -> None:
    size = 2 * CHUNK
    path = _write_file(tmp_path, size)
    gcs = FakeGcsSession(size, drop_calls=set(range(2, 1000)))

    with patch("encord.http.resumable_upload.requests.Session", return_value=gcs):
        with pytest.raises(UploadStalledError):
            _upload_scenario_file(_api_client(uuid.uuid4()), path, requests_settings=SETTINGS, chunk_size_bytes=CHUNK)

    assert (tmp_path / f"{path.name}{STATE_FILE_SUFFIX}").exists()


def test_a_refused_last_chunk_drops_the_state_so_the_next_call_starts_over(tmp_path: Path) -> None:
    # The file's content changed after its CRC32C was taken, with size and mtime kept (e.g. `cp -p`).
    size = CHUNK + 10
    path = _write_file(tmp_path, size)
    gcs = FakeGcsSession(size)

    with (
        patch("encord.http.resumable_upload.requests.Session", return_value=gcs),
        patch("encord.beta.scenarios._compute_crc32c", return_value=_crc32c(b"the file before it changed")),
    ):
        with pytest.raises(CloudUploadError, match="HTTP 400"):
            _upload_scenario_file(_api_client(uuid.uuid4()), path, requests_settings=SETTINGS, chunk_size_bytes=CHUNK)

    assert not (tmp_path / f"{path.name}{STATE_FILE_SUFFIX}").exists()


def test_an_unwritable_state_file_does_not_stop_the_upload(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    size = CHUNK + 10
    path = _write_file(tmp_path, size)
    gcs = FakeGcsSession(size)

    with (
        patch("encord.http.resumable_upload.requests.Session", return_value=gcs),
        patch("encord.beta.scenarios.os.open", side_effect=PermissionError("read-only directory")),
    ):
        result = _upload_scenario_file(
            _api_client(uuid.uuid4()), path, requests_settings=SETTINGS, chunk_size_bytes=CHUNK
        )

    assert result.size_bytes == size
    assert bytes(gcs.received) == path.read_bytes()
    assert "cannot be resumed" in caplog.text
