import os
import threading
import time
from datetime import datetime
from pathlib import Path

import pytest
import requests
from werkzeug.serving import make_server

from explainer.worker import run_worker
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
def flask_server():
    """Start the Flask Web API in a background thread for the test module.

    Uses Werkzeug's embedded WSGI server on an isolated port and shuts it
    down cleanly once all tests in this module complete.

    Yields:
        The base URL string of the running test server.
    """
    server = make_server(TEST_HOST, TEST_PORT, app)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield TEST_BASE_URL
    server.shutdown()
    thread.join(timeout=5)


@pytest.fixture(scope="module")
def explainer_worker():
    """Start the Explainer background worker with a fast 1-second poll interval.

    Skips processing tests if GEMINI_API_KEY is not configured in the environment.
    Runs as a daemon thread so it terminates automatically when pytest exits.

    Yields:
        The background Thread running the worker loop.
    """
    if not os.getenv("GEMINI_API_KEY"):
        pytest.skip("GEMINI_API_KEY is not set; skipping worker processing tests.")

    thread = threading.Thread(
        target=run_worker,
        kwargs={"poll_interval": 1},
        daemon=True,
    )
    thread.start()
    yield thread


@pytest.fixture
def api_client(flask_server):
    """Provide a configured Python Client connected to the test Flask server."""
    return Client(base_url=flask_server, timeout=15.0)


@pytest.fixture
def cleanup_uid():
    """Track created UIDs and remove their upload/output files after each test.

    Ensures test artifacts never accumulate in shared_data/ even if an
    assertion fails mid-test.
    """
    uids = []
    yield uids
    for uid in uids:
        for uploaded in UPLOADS_DIR.glob(f"{uid}__*"):
            uploaded.unlink(missing_ok=True)
        (OUTPUTS_DIR / f"{uid}.json").unlink(missing_ok=True)


def test_unknown_uid_raises_404(api_client: Client):
    """Verify that querying a non-existent UID raises an HTTP 404 error."""
    with pytest.raises(requests.HTTPError) as exc_info:
        api_client.status("00000000-0000-0000-0000-000000000000")

    assert exc_info.value.response is not None
    assert exc_info.value.response.status_code == 404


def test_upload_creates_file_with_uid_and_timestamp(api_client: Client, cleanup_uid):
    """Verify upload returns a UID and saves '{uid}__{timestamp}__{filename}'."""
    assert SAMPLE_PPTX.is_file(), f"Sample presentation missing at {SAMPLE_PPTX}"

    uid = api_client.upload(SAMPLE_PPTX)
    cleanup_uid.append(uid)

    assert isinstance(uid, str) and len(uid) > 0

    # Confirm the file exists in uploads/ following the naming contract
    matching_files = list(UPLOADS_DIR.glob(f"{uid}__*__{SAMPLE_PPTX.name}"))
    assert len(matching_files) == 1


def test_status_is_pending_immediately_after_upload(api_client: Client, cleanup_uid):
    """Verify status is 'pending' with parsed metadata before the worker starts.

    Note: This test runs before `explainer_worker` is initialized by later tests,
    guaranteeing the file remains unprocessed at the moment status is queried.
    """
    uid = api_client.upload(SAMPLE_PPTX)
    cleanup_uid.append(uid)

    status: Status = api_client.status(uid)
    assert status.status == "pending"
    assert status.is_done() is False
    assert status.filename == SAMPLE_PPTX.name
    assert isinstance(status.timestamp, datetime)
    assert status.explanation is None


def test_explainer_processes_once_and_marks_done(
    api_client: Client,
    explainer_worker,
    cleanup_uid,
):
    """Verify end-to-end processing, 'done' status, and worker idempotency."""
    uid = api_client.upload(SAMPLE_PPTX)
    cleanup_uid.append(uid)

    # Poll until the background worker finishes processing (timeout: 90s)
    deadline = time.time() + 90
    status = api_client.status(uid)
    while not status.is_done() and time.time() < deadline:
        time.sleep(2)
        status = api_client.status(uid)

    assert status.is_done() is True
    assert status.status == "done"
    assert isinstance(status.explanation, list)
    assert len(status.explanation) > 0

    # Record file modification time to verify it is not overwritten on next poll
    output_file = OUTPUTS_DIR / f"{uid}.json"
    assert output_file.is_file()
    first_mtime = output_file.stat().st_mtime

    # Wait longer than the worker's 1s poll interval and confirm no reprocessing
    time.sleep(3)
    assert output_file.stat().st_mtime == first_mtime