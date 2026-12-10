import asyncio
import json
import logging
import sys
import time
from datetime import datetime, timezone
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path

from sqlalchemy import select

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from db import Base, SessionLocal, Upload, UploadStatus, engine

try:
    from explainer.gemini_client import explain_all_slides
    from explainer.pptx_parser import extract_slides_text
except ImportError:
    from gemini_client import explain_all_slides
    from pptx_parser import extract_slides_text

# Shared paths resolved relative to project root (works from any working directory)
PROJECT_ROOT = Path(__file__).resolve().parent.parent
UPLOADS_DIR = PROJECT_ROOT / "shared_data" / "uploads"
OUTPUTS_DIR = PROJECT_ROOT / "shared_data" / "outputs"
LOGS_DIR = PROJECT_ROOT / "logs" / "explainer"

POLL_INTERVAL_SECONDS = 10


def setup_logging() -> logging.Logger:
    """Configure daily rotating logs and console output for the Explainer worker.

    Creates a dedicated log directory for the Explainer, rotates log files
    every midnight, retains logs from the last 5 days, and attaches handlers
    to the root logger so module-level logs (e.g., gemini_client) are also captured.

    Returns:
        The configured Logger instance for the Explainer worker.
    """
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    log_file = LOGS_DIR / "explainer.log"

    formatter = logging.Formatter(
        "%(asctime)s | %(levelname)s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    file_handler = TimedRotatingFileHandler(
        filename=log_file,
        when="midnight",
        interval=1,
        backupCount=5,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)

    # Configure root logger once to capture logs across all explainer modules
    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)
    if not any(isinstance(h, TimedRotatingFileHandler) for h in root_logger.handlers):
        root_logger.addHandler(file_handler)
        root_logger.addHandler(console_handler)

    return logging.getLogger("explainer_worker")


def process_single_upload(upload_id: int, logger: logging.Logger) -> None:
    """Process a single pending Upload record from the database.

    Transitions the upload status from 'pending' to 'processing', extracts slide
    text from the corresponding `<uid>.pptx` file, generates explanations via
    Gemini, writes the output JSON atomically to `<uid>.json`, and updates the
    database record with final status ('done' or 'failed'), `finish_time`, and
    `error_message` (if any).

    Args:
        upload_id: Primary key ID of the `Upload` row to process.
        logger: Logger instance used to record progress and errors.
    """
    with SessionLocal() as session:
        upload = session.get(Upload, upload_id)
        if upload is None or upload.status != UploadStatus.PENDING.value:
            return

        uid_str = str(upload.uid)
        upload_path = upload.upload_path
        output_path = upload.output_path

        # Mark task as actively processing so status queries reflect live progress
        upload.status = UploadStatus.PROCESSING.value
        session.commit()

        logger.info(
            "Starting processing | UID=%s | original_filename='%s'",
            uid_str,
            upload.filename,
        )
        start_time = time.perf_counter()

        try:
            if not upload_path.exists():
                raise FileNotFoundError(f"Uploaded file not found on disk: {upload_path}")

            # Extract cleaned slide text and query Gemini asynchronously
            slides = extract_slides_text(str(upload_path))
            explanations = asyncio.run(explain_all_slides(slides))

            # Write atomically via a temporary file so Flask never reads a half-written JSON
            temp_output = OUTPUTS_DIR / f"{uid_str}.json.tmp"
            with temp_output.open("w", encoding="utf-8") as f:
                json.dump(explanations, f, indent=2, ensure_ascii=False)
            temp_output.replace(output_path)

            # Update DB record upon successful completion
            upload.status = UploadStatus.DONE.value
            upload.finish_time = datetime.now(timezone.utc)
            upload.error_message = None
            session.commit()

            elapsed = time.perf_counter() - start_time
            logger.info(
                "Finished processing | UID=%s | slides=%d | duration=%.2fs",
                uid_str,
                len(explanations),
                elapsed,
            )

        except Exception as exc:
            # Record failure state and error details so the worker won't retry infinitely
            upload.status = UploadStatus.FAILED.value
            upload.finish_time = datetime.now(timezone.utc)
            upload.error_message = str(exc)
            session.commit()

            logger.error("Failed processing | UID=%s | error=%s", uid_str, exc, exc_info=True)


def run_worker(poll_interval: int = POLL_INTERVAL_SECONDS) -> None:
    """Continuously poll the database for pending uploads and process them in order.

    Ensures shared directories and database tables exist on startup, then runs
    an infinite loop querying for `Upload` records with status 'pending'
    (oldest first) and delegating each record to `process_single_upload`.

    Args:
        poll_interval: Number of seconds to sleep between database polling cycles.
    """
    UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    OUTPUTS_DIR.mkdir(parents=True, exist_ok=True)
    Base.metadata.create_all(bind=engine)
    logger = setup_logging()

    logger.info("Explainer worker started. Polling database every %ds.", poll_interval)

    while True:
        try:
            with SessionLocal() as session:
                pending_ids = session.scalars(
                    select(Upload.id)
                    .where(Upload.status == UploadStatus.PENDING.value)
                    .order_by(Upload.upload_time.asc(), Upload.id.asc())
                ).all()

            for upload_id in pending_ids:
                process_single_upload(upload_id, logger)

        except Exception as exc:
            logger.error("Unexpected error during polling loop: %s", exc, exc_info=True)

        time.sleep(poll_interval)


if __name__ == "__main__":
    run_worker()