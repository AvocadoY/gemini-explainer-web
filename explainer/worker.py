import asyncio
import json
import logging
import time
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path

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

DELIMITER = "__"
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


def extract_uid_from_filename(filename: str) -> str | None:
    """Extract the UID prefix from a stored upload filename.

    Expects filenames following the '<uid>__<timestamp>__<original_filename>' contract.

    Args:
        filename: The basename of a file inside the uploads directory.

    Returns:
        The extracted UID string if the format is valid, or None otherwise.
    """
    parts = filename.split(DELIMITER, maxsplit=2)
    if len(parts) != 3 or not parts[0]:
        return None
    return parts[0]


def process_single_file(upload_path: Path, logger: logging.Logger) -> None:
    """Parse a single presentation, generate Gemini explanations, and save output JSON.

    Skips files that do not match the expected naming convention or already have
    a corresponding output JSON file. Errors during parsing or API calls are
    logged without crashing the worker process.

    Args:
        upload_path: Full path to the uploaded .pptx file to process.
        logger: Logger instance used to record progress and errors.
    """
    uid = extract_uid_from_filename(upload_path.name)
    if not uid:
        logger.warning("Skipping unrecognized file format in uploads: %s", upload_path.name)
        return

    output_path = OUTPUTS_DIR / f"{uid}.json"
    if output_path.exists():
        return

    logger.info("Starting processing | UID=%s | file='%s'", uid, upload_path.name)
    start_time = time.perf_counter()

    try:
        # Extract cleaned slide text and query Gemini asynchronously
        slides = extract_slides_text(str(upload_path))
        explanations = asyncio.run(explain_all_slides(slides))

        # Write atomically via a temporary file so Flask never reads a half-written JSON
        temp_output = OUTPUTS_DIR / f"{uid}.json.tmp"
        with temp_output.open("w", encoding="utf-8") as f:
            json.dump(explanations, f, indent=2, ensure_ascii=False)
        temp_output.replace(output_path)

        elapsed = time.perf_counter() - start_time
        logger.info(
            "Finished processing | UID=%s | slides=%d | duration=%.2fs",
            uid,
            len(explanations),
            elapsed,
        )
    except Exception as exc:
        logger.error("Failed processing | UID=%s | error=%s", uid, exc, exc_info=True)


def run_worker(poll_interval: int = POLL_INTERVAL_SECONDS) -> None:
    """Continuously poll the uploads directory and process new presentations.

    Runs indefinitely, scanning for unprocessed .pptx files every `poll_interval`
    seconds and delegating each new upload to `process_single_file`.

    Args:
        poll_interval: Seconds to sleep between directory scans.
    """
    UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    OUTPUTS_DIR.mkdir(parents=True, exist_ok=True)
    logger = setup_logging()

    logger.info("Explainer worker started. Watching: %s", UPLOADS_DIR)

    while True:
        try:
            # Process uploads in deterministic sorted order, skipping already-completed UIDs
            for file_path in sorted(UPLOADS_DIR.glob("*.pptx")):
                uid = extract_uid_from_filename(file_path.name)
                if uid and not (OUTPUTS_DIR / f"{uid}.json").exists():
                    process_single_file(file_path, logger)
        except Exception as exc:
            logger.error("Unexpected error during scan loop: %s", exc, exc_info=True)

        time.sleep(poll_interval)


if __name__ == "__main__":
    run_worker()