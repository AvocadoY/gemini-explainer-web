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

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SAMPLE_PPTX = PROJECT_ROOT / "test.pptx"

TEST_HOST = "127.0.0.1"
TEST_PORT = 5055
TEST_BASE_URL = f"http://{TEST_HOST}:{TEST_PORT}"


@pytest.fixture(scope="module")
def flask_server():
    """Start the Flask Web API in a background thread for the test module."""
    server = make_server(TEST_HOST, TEST_PORT, app)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield TEST_BASE_URL
    server.shutdown()
    thread.join(timeout=5)


@pytest.fixture(scope="module")
def explainer_worker():
    """Start the Explainer background worker with a fast 1-second poll interval."""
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
    """Track created UIDs and remove their upload/output files after each test."""
    uids = []
    yield uids
    for uid in uids:
        for uploaded in UPLOADS_DIR.glob(f"{uid}__*"):
            uploaded.unlink(missing_ok=True)
        (OUTPUTS_DIR / f"{uid}.json").unlink(missing_ok=True)


def test_unknown_uid_raises_404(api_client: Client):
    """Client raises HTTPError (404) when querying a non-existent UID."""
    with pytest.raises(requests.HTTPError) as exc_info:
        api_client.status("00000000-0000-0000-0000-000000000000")

    assert exc_info.value.response is not None
    assert exc_info.value.response.status_code == 404


def test_upload_creates_file_with_uid_and_timestamp(api_client: Client, cleanup_uid):
    """Upload returns a UID and creates a file formatted as {uid}__{timestamp}__{filename}."""
    assert SAMPLE_PPTX.is_file(), f"Sample presentation missing at {SAMPLE_PPTX}"

    uid = api_client.upload(SAMPLE_PPTX)
    cleanup_uid.append(uid)

    assert isinstance(uid, str) and len(uid) > 0

    matching_files = list(UPLOADS_DIR.glob(f"{uid}__*__{SAMPLE_PPTX.name}"))
    assert len(matching_files) == 1


def test_status_is_pending_immediately_after_upload(api_client: Client, cleanup_uid):
    """Status returns 'pending' with parsed metadata when checked before worker runs."""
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
    """Explainer processes a new upload, sets status to 'done', and does not reprocess it."""
    uid = api_client.upload(SAMPLE_PPTX)
    cleanup_uid.append(uid)

    deadline = time.time() + 90
    status = api_client.status(uid)
    while not status.is_done() and time.time() < deadline:
        time.sleep(2)
        status = api_client.status(uid)

    assert status.is_done() is True
    assert status.status == "done"
    assert isinstance(status.explanation, list)
    assert len(status.explanation) > 0

    output_file = OUTPUTS_DIR / f"{uid}.json"
    assert output_file.is_file()
    first_mtime = output_file.stat().st_mtime

    # Wait longer than the worker's 1s poll interval to verify idempotency
    time.sleep(3)
    assert output_file.stat().st_mtime == first_mtime