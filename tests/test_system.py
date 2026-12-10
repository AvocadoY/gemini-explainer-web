import logging
import os
import sys
import threading
import time
import uuid
from collections.abc import Generator
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
import requests
from sqlalchemy import select
from werkzeug.serving import make_server

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from db import SessionLocal, Upload, UploadStatus, User
from explainer.worker import process_single_upload, run_worker
from gemini_explainer_client import Client, Status
from web_api.app import OUTPUTS_DIR, UPLOADS_DIR, app

# Resolve sample presentation path relative to project root
PROJECT_ROOT = Path(__file__).resolve().parent.parent
SAMPLE_PPTX = PROJECT_ROOT / "test.pptx"

# Dedicated host and port so tests do not collide with a running dev server
TEST_HOST = "127.0.0.1"
TEST_PORT = 5055
TEST_BASE_URL = f"http://{TEST_HOST}:{TEST_PORT}"


@pytest.fixture(scope="module")
def flask_server() -> Generator[str, None, None]:
    """Start the Flask Web API in a background daemon thread for the test module.

    Spins up Werkzeug's embedded WSGI server on an isolated host/port so HTTP
    requests from `Client` hit the real Flask routes without conflicting with
    any local development server, then shuts down cleanly after all tests run.

    Yields:
        str: The base URL of the running test server (e.g., 'http://127.0.0.1:5055').
    """
    server = make_server(TEST_HOST, TEST_PORT, app)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield TEST_BASE_URL
    server.shutdown()
    thread.join(timeout=5)


@pytest.fixture(scope="module")
def explainer_worker() -> Generator[threading.Thread, None, None]:
    """Start the Explainer background worker with a fast 1-second polling interval.

    Skips end-to-end Gemini processing tests automatically if `GEMINI_API_KEY`
    is not configured in the environment. Runs as a daemon thread so it exits
    automatically when pytest finishes.

    Yields:
        threading.Thread: The active background worker thread polling the DB.
    """
    if not os.getenv("GEMINI_API_KEY"):
        pytest.skip("GEMINI_API_KEY is not set; skipping live worker processing test.")

    thread = threading.Thread(
        target=run_worker,
        kwargs={"poll_interval": 1},
        daemon=True,
    )
    thread.start()
    yield thread


@pytest.fixture
def api_client(flask_server: str) -> Client:
    """Create a Python API client configured to communicate with the test server.

    Args:
        flask_server: Base URL provided by the `flask_server` module fixture.

    Returns:
        Client: An initialized `Client` instance pointing at the test Flask server.
    """
    return Client(base_url=flask_server, timeout=15.0)


@pytest.fixture
def cleanup_artifacts() -> Generator[dict[str, list[str]], None, None]:
    """Track test-generated UIDs and user emails and clean them up after each test.

    Removes physical `.pptx` upload files, `.json` (and `.json.tmp`) output files,
    as well as corresponding `Upload` and `User` rows from the SQLite database
    during teardown—even if an assertion fails mid-test.

    Yields:
        dict[str, list[str]]: A mutable registry with `'uids'` and `'emails'` lists
        that tests append to as artifacts are created.
    """
    uids: list[str] = []
    emails: list[str] = []
    yield {"uids": uids, "emails": emails}

    for uid_str in uids:
        (UPLOADS_DIR / f"{uid_str}.pptx").unlink(missing_ok=True)
        (OUTPUTS_DIR / f"{uid_str}.json").unlink(missing_ok=True)
        (OUTPUTS_DIR / f"{uid_str}.json.tmp").unlink(missing_ok=True)

    with SessionLocal() as session:
        for uid_str in uids:
            try:
                parsed_uid = uuid.UUID(uid_str)
                upload = session.scalar(select(Upload).where(Upload.uid == parsed_uid))
                if upload is not None:
                    session.delete(upload)
            except ValueError:
                pass

        for email in emails:
            user = session.scalar(select(User).where(User.email == email.lower()))
            if user is not None:
                session.delete(user)

        session.commit()


# ---------------------------------------------------------------------------
# 1. Database & ORM Layer Tests
# ---------------------------------------------------------------------------


def test_db_user_upload_relationship_and_cascade_delete() -> None:
    """Verify ORM User-Upload relationship mapping and cascade deletion behavior.

    Creates a `User` associated with two `Upload` records, confirms bidirectional
    relationship access (`user.uploads`), deletes the `User`, and verifies that
    all child `Upload` rows are automatically deleted via `cascade="all, delete-orphan"`.
    """
    test_email = f"cascade_{uuid.uuid4().hex[:8]}@example.com"

    with SessionLocal() as session:
        user = User(email=test_email)
        upload_1 = Upload(filename="deck1.pptx", user=user)
        upload_2 = Upload(filename="deck2.pptx", user=user)
        session.add(user)
        session.commit()

        assert len(user.uploads) == 2
        uid_1, uid_2 = upload_1.uid, upload_2.uid

        # Deleting the user must automatically delete all associated uploads
        session.delete(user)
        session.commit()

        assert session.scalar(select(User).where(User.email == test_email)) is None
        assert session.scalar(select(Upload).where(Upload.uid == uid_1)) is None
        assert session.scalar(select(Upload).where(Upload.uid == uid_2)) is None


# ---------------------------------------------------------------------------
# 2. Web API & Client Tests (run before starting background worker)
# ---------------------------------------------------------------------------


def test_unknown_uid_raises_404(api_client: Client) -> None:
    """Verify querying a non-existent UID raises an HTTP 404 Not Found error.

    Args:
        api_client: Configured `Client` fixture connected to the test server.
    """
    with pytest.raises(requests.HTTPError) as exc_info:
        api_client.status("00000000-0000-0000-0000-000000000000")

    assert exc_info.value.response is not None
    assert exc_info.value.response.status_code == 404


def test_anonymous_upload_saves_uid_only_filename(
    api_client: Client,
    cleanup_artifacts: dict[str, list[str]],
) -> None:
    """Verify anonymous upload creates a UID and stores '<uid>.pptx' without metadata in filename.

    Args:
        api_client: Configured `Client` fixture connected to the test server.
        cleanup_artifacts: Teardown fixture tracking created UIDs for cleanup.
    """
    assert SAMPLE_PPTX.is_file(), f"Sample presentation missing at {SAMPLE_PPTX}"

    uid = api_client.upload(SAMPLE_PPTX)
    cleanup_artifacts["uids"].append(uid)

    assert isinstance(uid, str) and len(uid) > 0
    expected_file = UPLOADS_DIR / f"{uid}.pptx"
    assert expected_file.is_file()


def test_upload_with_invalid_email_returns_400(api_client: Client) -> None:
    """Verify uploading a file with a malformed email address returns HTTP 400 Bad Request.

    Args:
        api_client: Configured `Client` fixture connected to the test server.
    """
    with pytest.raises(requests.HTTPError) as exc_info:
        api_client.upload(SAMPLE_PPTX, email="not-a-valid-email")

    assert exc_info.value.response is not None
    assert exc_info.value.response.status_code == 400


def test_status_is_pending_immediately_after_upload(
    api_client: Client,
    cleanup_artifacts: dict[str, list[str]],
) -> None:
    """Verify a newly uploaded file has status 'pending' and valid DB metadata before processing.

    Runs prior to `explainer_worker` initialization so the task remains unprocessed
    when `/status` is queried.

    Args:
        api_client: Configured `Client` fixture connected to the test server.
        cleanup_artifacts: Teardown fixture tracking created UIDs for cleanup.
    """
    uid = api_client.upload(SAMPLE_PPTX)
    cleanup_artifacts["uids"].append(uid)

    status: Status = api_client.status(uid)
    assert status.status == "pending"
    assert status.is_done() is False
    assert status.uid == uid
    assert status.filename == SAMPLE_PPTX.name
    assert isinstance(status.timestamp, datetime)
    assert status.finish_time is None
    assert status.error_message is None
    assert status.explanation is None


def test_status_by_email_and_filename_returns_latest_and_history(
    api_client: Client,
    cleanup_artifacts: dict[str, list[str]],
) -> None:
    """Verify status lookup by (email, filename) returns the latest upload and /history lists all.

    Uploads the same presentation twice under the same user email, checks that
    `client.status(email=..., filename=...)` resolves to the second (most recent)
    upload, and confirms `client.history(email)` returns both records newest-first.

    Args:
        api_client: Configured `Client` fixture connected to the test server.
        cleanup_artifacts: Teardown fixture tracking created UIDs and emails for cleanup.
    """
    test_email = f"user_{uuid.uuid4().hex[:8]}@example.com"
    cleanup_artifacts["emails"].append(test_email)

    uid_first = api_client.upload(SAMPLE_PPTX, email=test_email)
    cleanup_artifacts["uids"].append(uid_first)

    uid_second = api_client.upload(SAMPLE_PPTX, email=test_email)
    cleanup_artifacts["uids"].append(uid_second)

    # Querying by (email, filename) must return the most recent upload (uid_second)
    latest_status = api_client.status(email=test_email, filename=SAMPLE_PPTX.name)
    assert latest_status.uid == uid_second
    assert latest_status.filename == SAMPLE_PPTX.name
    assert latest_status.status == "pending"

    # Querying history must return both uploads ordered newest-first
    history: list[dict[str, Any]] = api_client.history(test_email)
    assert len(history) == 2
    assert history[0]["uid"] == uid_second
    assert history[1]["uid"] == uid_first


def test_history_unknown_user_returns_404(api_client: Client) -> None:
    """Verify requesting upload history for an unregistered email raises HTTP 404.

    Args:
        api_client: Configured `Client` fixture connected to the test server.
    """
    with pytest.raises(requests.HTTPError) as exc_info:
        api_client.history("nobody_here_12345@example.com")

    assert exc_info.value.response is not None
    assert exc_info.value.response.status_code == 404


# ---------------------------------------------------------------------------
# 3. Worker Failure Handling & Live End-to-End Test
# ---------------------------------------------------------------------------


def test_worker_marks_missing_file_as_failed(
    cleanup_artifacts: dict[str, list[str]],
) -> None:
    """Verify the worker marks an upload as 'failed' with error details when its file is missing.

    Inserts a pending `Upload` record pointing to a non-existent `.pptx` file,
    invokes `process_single_upload` directly, and confirms `status` becomes
    `'failed'`, `finish_time` is recorded, and `error_message` is populated.

    Args:
        cleanup_artifacts: Teardown fixture tracking created UIDs for cleanup.
    """
    with SessionLocal() as session:
        upload = Upload(filename="missing_file.pptx", status=UploadStatus.PENDING.value)
        session.add(upload)
        session.commit()
        upload_id = upload.id
        uid_str = str(upload.uid)
        cleanup_artifacts["uids"].append(uid_str)

    process_single_upload(upload_id, logging.getLogger("test_worker"))

    with SessionLocal() as session:
        refreshed = session.get(Upload, upload_id)
        assert refreshed is not None
        assert refreshed.status == UploadStatus.FAILED.value
        assert refreshed.finish_time is not None
        assert refreshed.error_message is not None and len(refreshed.error_message) > 0


def test_explainer_processes_once_and_marks_done(
    api_client: Client,
    explainer_worker: threading.Thread,
    cleanup_artifacts: dict[str, list[str]],
) -> None:
    """Verify end-to-end processing, 'done' status, `finish_time`, and worker idempotency.

    Uploads a real `.pptx` file, polls until the background worker transitions it
    to `'done'`, verifies the parsed explanation and `finish_time`, and confirms
    subsequent polling cycles do not reprocess the completed record.

    Args:
        api_client: Configured `Client` fixture connected to the test server.
        explainer_worker: Active background worker fixture polling the DB.
        cleanup_artifacts: Teardown fixture tracking created UIDs for cleanup.
    """
    uid = api_client.upload(SAMPLE_PPTX)
    cleanup_artifacts["uids"].append(uid)

    # Poll until the background worker finishes processing (timeout: 90s)
    deadline = time.time() + 90
    status = api_client.status(uid)
    while not status.is_done() and time.time() < deadline:
        time.sleep(2)
        status = api_client.status(uid)

    assert status.is_done() is True
    assert status.status == "done"
    assert isinstance(status.finish_time, datetime)
    assert status.error_message is None
    assert isinstance(status.explanation, list)
    assert len(status.explanation) > 0

    # Record file modification time to verify it is not overwritten on next poll
    output_file = OUTPUTS_DIR / f"{uid}.json"
    assert output_file.is_file()
    first_mtime = output_file.stat().st_mtime

    # Wait longer than the worker's 1s poll interval and confirm no reprocessing
    time.sleep(3)
    assert output_file.stat().st_mtime == first_mtime