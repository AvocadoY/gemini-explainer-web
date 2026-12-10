import json
import logging
import sys
import os
import uuid
from datetime import datetime, timezone
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path

from email_validator import EmailNotValidError, validate_email
from flask import Flask, Response, jsonify, request
from sqlalchemy import select
from werkzeug.utils import secure_filename

# Resolve shared directories relative to this file so the app runs from any working directory
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from db import Base, SessionLocal, Upload, UploadStatus, User, engine

UPLOADS_DIR = PROJECT_ROOT / "shared_data" / "uploads"
OUTPUTS_DIR = PROJECT_ROOT / "shared_data" / "outputs"
LOGS_DIR = PROJECT_ROOT / "logs" / "web_api"

app = Flask(__name__)

# Ensure required shared folders and database tables exist at startup
UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
OUTPUTS_DIR.mkdir(parents=True, exist_ok=True)
Base.metadata.create_all(bind=engine)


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


CHECK_EMAIL_DELIVERABILITY = os.getenv("CHECK_EMAIL_DELIVERABILITY", "false").lower() == "true"

def _validate_and_normalize_email(raw_email: str) -> str:
    """Validate an email address format and normalize it for consistent DB storage.

    Strips leading/trailing whitespace, validates the address using the
    `email_validator` library (performing live DNS/MX deliverability checks only
    when `CHECK_EMAIL_DELIVERABILITY` is enabled), and converts the normalized
    address to lowercase so lookups are case-insensitive.

    Args:
        raw_email: The raw email string received from the HTTP request.

    Returns:
        The validated, trimmed, lowercase email address string (e.g.,
        'user@example.com').

    Raises:
        EmailNotValidError: If `raw_email` is malformed or fails validation.
    """
    info = validate_email(raw_email.strip(), check_deliverability=CHECK_EMAIL_DELIVERABILITY)
    return info.normalized.lower()


def _format_dt(dt: datetime | None) -> str | None:
    """Format a datetime object as an ISO-8601 UTC string.

    Args:
        dt: A timezone-aware or naive datetime object (assumed UTC if naive),
            or None if the timestamp has not been set yet.

    Returns:
        An ISO-8601 formatted timestamp string in UTC, or None if `dt` is None.
    """
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()


@app.route("/upload", methods=["POST"])
def upload_file() -> tuple[Response, int]:
    """Handle POST requests to upload a presentation file.

    Validates the attached .pptx file and optional user email address, creates
    or retrieves the corresponding User record, persists a new Upload record
    in the database with status 'pending', and saves the physical file using
    only its generated UID (`<uid>.pptx`).

    Returns:
        A tuple of (Flask JSON Response, HTTP status code):
        - 201 Created with `{"uid": "<uuid>"}` on success.
        - 400 Bad Request with `{"error": "<reason>"}` if validation fails.
    """
    # 1. Validate that a .pptx file was attached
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

    # 2. Validate optional email (if omitted, upload proceeds as anonymous)
    raw_email = request.form.get("email")
    normalized_email: str | None = None
    if raw_email and raw_email.strip():
        try:
            normalized_email = _validate_and_normalize_email(raw_email)
        except EmailNotValidError as exc:
            logger.warning("Upload rejected: invalid email '%s' (%s)", raw_email, exc)
            return jsonify({"error": f"Invalid email address: {exc}"}), 400

    # 3. Persist User (if email provided) and Upload record in the DB
    with SessionLocal() as session:
        user: User | None = None
        if normalized_email:
            user = session.scalar(select(User).where(User.email == normalized_email))
            if user is None:
                user = User(email=normalized_email)
                session.add(user)

        upload_uid = uuid.uuid4()
        upload = Upload(
            uid=upload_uid,
            filename=original_filename,
            status=UploadStatus.PENDING.value,
            user=user,
        )
        uploaded_file.save(upload.upload_path)
        session.add(upload)
        session.commit()
        uid_str = str(upload.uid)

    logger.info(
        "Uploaded file '%s' assigned UID=%s (user=%s)",
        original_filename,
        uid_str,
        normalized_email or "anonymous",
    )
    return jsonify({"uid": uid_str}), 201


@app.route("/status", methods=["GET"])
@app.route("/status/<uid>", methods=["GET"])
def get_status(uid: str | None = None) -> tuple[Response, int]:
    """Retrieve the processing status and explanation for an upload.

    Supports lookup either by 'uid' (provided as a URL path segment or query
    parameter) or by the combination of 'email' and 'filename' query parameters
    (returning the most recent matching upload for that user).

    Args:
        uid: Optional unique identifier passed via the `/status/<uid>` route.

    Returns:
        A tuple of (Flask JSON Response, HTTP status code):
        - 200 OK with upload metadata (`uid`, `status`, `filename`, `timestamp`,
          `finish_time`, `error_message`, and `explanation`).
        - 400 Bad Request if required query parameters are missing or invalid.
        - 404 Not Found if no matching upload record exists.
    """
    query_uid = uid or request.args.get("uid")
    query_email = request.args.get("email")
    query_filename = request.args.get("filename")

    with SessionLocal() as session:
        upload: Upload | None = None

        if query_uid:
            try:
                parsed_uid = uuid.UUID(query_uid.strip())
            except ValueError:
                logger.info("Status check for malformed UID=%s -> 404", query_uid)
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

            upload = session.scalar(select(Upload).where(Upload.uid == parsed_uid))

        elif query_email and query_filename:
            try:
                normalized_email = _validate_and_normalize_email(query_email)
            except EmailNotValidError as exc:
                return jsonify({"error": f"Invalid email address: {exc}"}), 400

            safe_filename = secure_filename(query_filename)
            stmt = (
                select(Upload)
                .join(User)
                .where(User.email == normalized_email, Upload.filename == safe_filename)
                .order_by(Upload.upload_time.desc(), Upload.id.desc())
            )
            upload = session.scalar(stmt)

        else:
            return (
                jsonify({"error": "Provide either 'uid' or both 'email' and 'filename'"}),
                400,
            )

        if upload is None:
            logger.info("Status check found no matching upload -> 404")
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

        explanation_data = None
        if upload.is_done and upload.output_path.exists():
            with upload.output_path.open("r", encoding="utf-8") as f:
                explanation_data = json.load(f)

        logger.info("Status check for UID=%s -> %s", upload.uid, upload.status)
        return (
            jsonify(
                {
                    "uid": str(upload.uid),
                    "status": upload.status,
                    "filename": upload.filename,
                    "timestamp": _format_dt(upload.upload_time),
                    "finish_time": _format_dt(upload.finish_time),
                    "error_message": upload.error_message,
                    "explanation": explanation_data,
                }
            ),
            200,
        )


@app.route("/history", methods=["GET"])
def get_history() -> tuple[Response, int]:
    """Retrieve all past uploads associated with a given user email address.

    Reads the required `email` query parameter, validates and normalizes it,
    and returns all matching Upload records ordered from newest to oldest.

    Returns:
        A tuple of (Flask JSON Response, HTTP status code):
        - 200 OK with a JSON list of upload summary objects [...]
        - 400 Bad Request if `email` is missing or malformed.
        - 404 Not Found if no user exists with the given email address.
    """
    raw_email = request.args.get("email")
    if not raw_email or not raw_email.strip():
        return jsonify({"error": "Missing required 'email' query parameter"}), 400

    try:
        normalized_email = _validate_and_normalize_email(raw_email)
    except EmailNotValidError as exc:
        return jsonify({"error": f"Invalid email address: {exc}"}), 400

    with SessionLocal() as session:
        user = session.scalar(select(User).where(User.email == normalized_email))
        if user is None:
            return jsonify({"error": "User not found"}), 404

        uploads = session.scalars(
            select(Upload)
            .where(Upload.user_id == user.id)
            .order_by(Upload.upload_time.desc(), Upload.id.desc())
        ).all()

        history_items = [
            {
                "uid": str(item.uid),
                "filename": item.filename,
                "upload_time": _format_dt(item.upload_time),
                "finish_time": _format_dt(item.finish_time),
                "status": item.status,
                "error_message": item.error_message,
            }
            for item in uploads
        ]

    logger.info("History check for user '%s' returned %d items", normalized_email, len(history_items))
    return jsonify(history_items), 200


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False)