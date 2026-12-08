import json
import logging
import uuid
from datetime import datetime, timezone
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path

from flask import Flask, jsonify, request
from werkzeug.utils import secure_filename

# Resolve shared directories relative to this file so the app runs from any working directory
PROJECT_ROOT = Path(__file__).resolve().parent.parent
UPLOADS_DIR = PROJECT_ROOT / "shared_data" / "uploads"
OUTPUTS_DIR = PROJECT_ROOT / "shared_data" / "outputs"
LOGS_DIR = PROJECT_ROOT / "logs" / "web_api"

DELIMITER = "__"

app = Flask(__name__)

# Ensure required shared folders exist at startup
UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
OUTPUTS_DIR.mkdir(parents=True, exist_ok=True)


def setup_logging() -> logging.Logger:
    """Configure daily rotating file logs for Flask and Werkzeug.

    Creates a dedicated log directory for the web API, rotates log files
    every midnight, and retains logs from the last 5 days.

    Returns:
        The configured Logger instance for the web API.
    """
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    log_file = LOGS_DIR / "web_api.log"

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

    # Attach handler to Werkzeug so automatic HTTP request logs are also saved
    werkzeug_logger = logging.getLogger("werkzeug")
    werkzeug_logger.setLevel(logging.INFO)
    if not any(isinstance(h, TimedRotatingFileHandler) for h in werkzeug_logger.handlers):
        werkzeug_logger.addHandler(file_handler)

    app_logger = logging.getLogger("web_api")
    app_logger.setLevel(logging.INFO)
    if not any(isinstance(h, TimedRotatingFileHandler) for h in app_logger.handlers):
        app_logger.addHandler(file_handler)

    return app_logger


logger = setup_logging()


@app.route("/upload", methods=["POST"])
def upload_file():
    """Handle POST requests to upload a presentation file.

    Validates the attached .pptx file, generates a unique identifier (UID) and
    UTC timestamp, saves the file in the shared uploads directory using the
    format '<uid>__<timestamp>__<original_filename>', and returns the UID.

    Returns:
        A JSON response containing the generated 'uid' (201 Created),
        or an error message (400 Bad Request) if validation fails.
    """
    if "file" not in request.files:
        logger.warning("Upload rejected: missing 'file' field in request.")
        return jsonify({"error": "No file part in the request"}), 400

    uploaded_file = request.files["file"]
    if not uploaded_file.filename:
        logger.warning("Upload rejected: empty filename.")
        return jsonify({"error": "No file selected"}), 400

    # Sanitize the original filename to prevent unsafe path characters
    original_filename = secure_filename(uploaded_file.filename)
    if not original_filename.lower().endswith(".pptx"):
        logger.warning("Upload rejected: unsupported file type '%s'.", original_filename)
        return jsonify({"error": "Only .pptx files are supported"}), 400

    # Use a Windows-safe timestamp format (no colons) paired with a unique UUID
    uid = str(uuid.uuid4())
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    stored_filename = f"{uid}{DELIMITER}{timestamp}{DELIMITER}{original_filename}"
    destination = UPLOADS_DIR / stored_filename

    uploaded_file.save(destination)
    logger.info("Uploaded file '%s' assigned UID=%s", original_filename, uid)

    return jsonify({"uid": uid}), 201


@app.route("/status/<uid>", methods=["GET"])
def get_status(uid: str):
    """Retrieve the processing status and explanation for a given upload UID.

    Checks the uploads and outputs directories to determine whether the file
    does not exist ('not found'), is still awaiting processing ('pending'),
    or has been processed ('done').

    Args:
        uid: The unique identifier returned when the file was uploaded.

    Returns:
        A JSON response containing 'status', 'filename', 'timestamp', and
        'explanation' (with HTTP 200 if found, or 404 if not found).
    """
    # Strip any directory components to guard against path traversal
    safe_uid = Path(uid).name
    matching_uploads = list(UPLOADS_DIR.glob(f"{safe_uid}{DELIMITER}*"))

    if not matching_uploads:
        logger.info("Status check for unknown UID=%s -> 404", safe_uid)
        return (
            jsonify(
                {
                    "status": "not found",
                    "filename": None,
                    "timestamp": None,
                    "explanation": None,
                }
            ),
            404,
        )

    # Extract original metadata from '<uid>__<timestamp>__<original_filename>'
    upload_path = matching_uploads[0]
    parts = upload_path.name.split(DELIMITER, maxsplit=2)
    if len(parts) != 3:
        logger.error("Malformed upload filename encountered: %s", upload_path.name)
        return jsonify({"error": "Corrupted upload metadata"}), 500

    _, raw_timestamp, original_filename = parts
    iso_timestamp = datetime.strptime(raw_timestamp, "%Y%m%dT%H%M%SZ").replace(
        tzinfo=timezone.utc
    ).isoformat()

    # Check if the Explainer worker has generated the output JSON yet
    output_path = OUTPUTS_DIR / f"{safe_uid}.json"
    if output_path.exists():
        with output_path.open("r", encoding="utf-8") as f:
            explanation_data = json.load(f)

        logger.info("Status check for UID=%s -> done", safe_uid)
        return jsonify(
            {
                "status": "done",
                "filename": original_filename,
                "timestamp": iso_timestamp,
                "explanation": explanation_data,
            }
        ), 200

    logger.info("Status check for UID=%s -> pending", safe_uid)
    return jsonify(
        {
            "status": "pending",
            "filename": original_filename,
            "timestamp": iso_timestamp,
            "explanation": None,
        }
    ), 200


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False)