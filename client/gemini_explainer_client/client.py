from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import requests


@dataclass
class Status:
    """Represents the processing status and result of an uploaded presentation.

    Attributes:
        status: Current processing state ('pending', 'processing', 'done', 'failed', or 'not found').
        filename: Original name of the uploaded presentation file.
        timestamp: Parsed UTC datetime indicating when the file was uploaded.
        explanation: Parsed slide explanations once processing is complete, or None.
        uid: Unique identifier (UUID string) of the upload record, if available.
        finish_time: Parsed UTC datetime when processing finished (done/failed), or None.
        error_message: Error details if processing failed, or None.
    """

    status: str
    filename: str | None
    timestamp: datetime | None
    explanation: list[dict[str, Any]] | None
    uid: str | None = None
    finish_time: datetime | None = None
    error_message: str | None = None

    def is_done(self) -> bool:
        """Check whether the presentation has finished processing successfully.

        Returns:
            True if `status` is 'done', False otherwise.
        """
        return self.status == "done"


class Client:
    """HTTP client for interacting with the Gemini-Explainer Web API."""

    def __init__(self, base_url: str = "http://127.0.0.1:5000", timeout: float = 15.0) -> None:
        """Initialize the API client.

        Args:
            base_url: Root URL of the running Gemini-Explainer Web API.
            timeout: Maximum seconds to wait for HTTP responses.
        """
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def upload(self, file_path: str | Path, email: str | None = None) -> str:
        """Upload a .pptx presentation to the Web API, optionally linked to a user email.

        Args:
            file_path: Path to the local .pptx file to upload.
            email: Optional user email address to associate with the upload. If omitted
                or None, the presentation is uploaded anonymously.

        Returns:
            The unique identifier (UID) assigned to the uploaded file.

        Raises:
            FileNotFoundError: If `file_path` does not exist on disk.
            requests.HTTPError: If the server responds with an error status code
                (e.g., invalid file type or malformed email address).
        """
        path = Path(file_path)
        if not path.is_file():
            raise FileNotFoundError(f"File not found: {path}")

        url = f"{self.base_url}/upload"
        form_data: dict[str, str] = {}
        if email and email.strip():
            form_data["email"] = email.strip()

        with path.open("rb") as f:
            files = {
                "file": (
                    path.name,
                    f,
                    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
                )
            }
            response = requests.post(
                url,
                files=files,
                data=form_data or None,
                timeout=self.timeout,
            )

        response.raise_for_status()
        data = response.json()
        return data["uid"]

    def status(
        self,
        uid: str | None = None,
        *,
        email: str | None = None,
        filename: str | None = None,
    ) -> Status:
        """Retrieve and parse the current status of an uploaded file.

        Supports querying either by `uid` directly or by the combination of
        `email` and `filename` (which retrieves the user's most recent upload
        matching that filename).

        Args:
            uid: Optional unique identifier returned by `upload()`.
            email: Optional user email address (must be paired with `filename`).
            filename: Optional original presentation filename (must be paired with `email`).

        Returns:
            A populated `Status` dataclass instance.

        Raises:
            ValueError: If neither `uid` nor both `email` and `filename` are provided.
            requests.HTTPError: If the upload is not found (404) or another HTTP error occurs.
        """
        params: dict[str, str] = {}
        if uid:
            params["uid"] = uid.strip()
        elif email and filename:
            params["email"] = email.strip()
            params["filename"] = filename.strip()
        else:
            raise ValueError("Provide either 'uid' or both 'email' and 'filename'.")

        url = f"{self.base_url}/status"
        response = requests.get(url, params=params, timeout=self.timeout)
        response.raise_for_status()

        data = response.json()
        raw_ts = data.get("timestamp")
        raw_finish = data.get("finish_time")

        parsed_ts = datetime.fromisoformat(raw_ts) if raw_ts else None
        parsed_finish = datetime.fromisoformat(raw_finish) if raw_finish else None

        return Status(
            status=data["status"],
            filename=data.get("filename"),
            timestamp=parsed_ts,
            explanation=data.get("explanation"),
            uid=data.get("uid"),
            finish_time=parsed_finish,
            error_message=data.get("error_message"),
        )

    def history(self, email: str) -> list[dict[str, Any]]:
        """Retrieve all past upload records associated with a given user email.

        Args:
            email: User email address whose upload history should be fetched.

        Returns:
            A list of dictionaries (ordered newest first), each containing `uid`,
            `filename`, `upload_time`, `finish_time`, `status`, and `error_message`.

        Raises:
            ValueError: If `email` is empty or whitespace.
            requests.HTTPError: If the email is invalid (400) or user is not found (404).
        """
        if not email or not email.strip():
            raise ValueError("Email must be a non-empty string.")

        url = f"{self.base_url}/history"
        response = requests.get(url, params={"email": email.strip()}, timeout=self.timeout)
        response.raise_for_status()
        return response.json()