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

# Dedicated host and port for isolated test execution
TEST_HOST = "127.0.0.1"
TEST_PORT = 5055
TEST_BASE_URL = f"http://{TEST_HOST}:{TEST_PORT}"


@pytest.fixture(scope="module")
def flask_server():
    """Start the Flask Web API in a background thread for the test module.

    Uses Werkzeug's embedded WSGI server on an isolated port so tests do not
    collide with any locally running development server, and cleanly shuts
    it down once all module tests complete.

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

    Skips end-to-end processing tests if GEMINI_API_KEY is not configured in the
    environment. Runs as a daemon thread so it terminates automatically on exit.

    Yields:
        The background Thread running the worker loop.
    """
    if not os.getenv("GEMINI_API_KEY"):
        pytest.skip("GEMINI_API_KEY is not set; skipping end-to-end system tests.")

    thread = threading.Thread(
        target=run_worker,
        kwargs={"poll_interval": 1},
        daemon=True,
    )
    thread.start()
    yield thread


@pytest.fixture
def api_client(flask_server):
    """Provide a configured Python Client connected to the test Flask server.

    Args:
        flask_server: Base URL yielded by the `flask_server` fixture.

    Returns:
        An initialized `Client` instance pointing at the test server.
    """
    return Client(base_url=flask_server, timeout=15.0)


def test_unknown_uid_raises_404(api_client: Client):
    """Verify that querying a non-existent UID raises an HTTP 404 error.

    Args:
        api_client: Configured `Client` fixture.
    """
    with pytest.raises(requests.HTTPError) as exc_info:
        api_client.status("00000000-0000-0000-0000-000000000000")

    assert exc_info.value.response is not None
    assert exc_info.value.response.status_code == 404


def test_end_to_end_upload_process_and_no_reprocessing(
    api_client: Client,
    explainer_worker,
):
    """Verify full system lifecycle: upload, pending state, processing, and idempotency.

    Confirms that:
    1. Uploading a .pptx file returns a valid UID.
    2. Initial status returns metadata and a parsed datetime timestamp.
    3. The background worker processes the file and updates status to 'done'.
    4. Subsequent poll cycles do not overwrite or reprocess completed outputs.

    Args:
        api_client: Configured `Client` fixture.
        explainer_worker: Active background worker fixture.
    """
    assert SAMPLE_PPTX.is_file(), f"Sample presentation missing at {SAMPLE_PPTX}"

    created_uid = None
    try:
        # 1. Upload presentation via the Python Client
        created_uid = api_client.upload(SAMPLE_PPTX)
        assert isinstance(created_uid, str) and len(created_uid) > 0

        # 2. Immediately verify initial status and parsed metadata
        initial_status: Status = api_client.status(created_uid)
        assert initial_status.filename == SAMPLE_PPTX.name
        assert isinstance(initial_status.timestamp, datetime)
        assert initial_status.status in ("pending", "done")

        # 3. Poll until the background worker finishes processing (timeout: 90s)
        deadline = time.time() + 90
        final_status = initial_status
        while not final_status.is_done() and time.time() < deadline:
            time.sleep(2)
            final_status = api_client.status(created_uid)

        assert final_status.is_done() is True
        assert final_status.status == "done"
        assert isinstance(final_status.explanation, list)
        assert len(final_status.explanation) > 0
        assert "title" in final_status.explanation[0]
        assert "explanation" in final_status.explanation[0]

        # 4. Verify the worker does NOT reprocess an already-completed file
        output_file = OUTPUTS_DIR / f"{created_uid}.json"
        assert output_file.is_file()
        first_mtime = output_file.stat().st_mtime

        # Wait longer than the worker's 1s poll interval and verify file wasn't rewritten
        time.sleep(3)
        second_mtime = output_file.stat().st_mtime
        assert first_mtime == second_mtime, "Worker reprocessed an already-completed file!"

    finally:
        # Always remove temporary test artifacts from shared_data/
        if created_uid:
            for uploaded in UPLOADS_DIR.glob(f"{created_uid}__*"):
                uploaded.unlink(missing_ok=True)
            (OUTPUTS_DIR / f"{created_uid}.json").unlink(missing_ok=True)