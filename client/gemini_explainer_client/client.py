from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import requests


@dataclass
class Status:
    """Represents the processing status and result of an uploaded presentation.

    Attributes:
        status: Current processing state ('pending', 'done', or 'not found').
        filename: Original name of the uploaded presentation file.
        timestamp: Parsed UTC datetime indicating when the file was uploaded.
        explanation: Parsed slide explanations once processing is complete, or None.
    """

    status: str
    filename: str | None
    timestamp: datetime | None
    explanation: list[dict[str, Any]] | None

    def is_done(self) -> bool:
        """Check whether the presentation has finished processing.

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

    def upload(self, file_path: str | Path) -> str:
        """Upload a .pptx presentation to the Web API.

        Args:
            file_path: Path to the local .pptx file to upload.

        Returns:
            The unique identifier (UID) assigned to the uploaded file.

        Raises:
            FileNotFoundError: If `file_path` does not exist on disk.
            requests.HTTPError: If the server responds with an error status code.
        """
        path = Path(file_path)
        if not path.is_file():
            raise FileNotFoundError(f"File not found: {path}")

        url = f"{self.base_url}/upload"
        with path.open("rb") as f:
            files = {
                "file": (
                    path.name,
                    f,
                    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
                )
            }
            response = requests.post(url, files=files, timeout=self.timeout)

        # Raise an exception on 4xx/5xx HTTP status codes
        response.raise_for_status()
        data = response.json()
        return data["uid"]

    def status(self, uid: str) -> Status:
        """Retrieve and parse the current status of an uploaded file.

        Args:
            uid: The unique identifier returned by `upload()`.

        Returns:
            A populated `Status` dataclass instance.

        Raises:
            requests.HTTPError: If the UID is not found (404) or another HTTP error occurs.
        """
        url = f"{self.base_url}/status/{uid}"
        response = requests.get(url, timeout=self.timeout)
        response.raise_for_status()

        data = response.json()
        raw_ts = data.get("timestamp")
        # Convert the ISO-8601 timestamp string back into a Python datetime object
        parsed_ts = datetime.fromisoformat(raw_ts) if raw_ts else None

        return Status(
            status=data["status"],
            filename=data.get("filename"),
            timestamp=parsed_ts,
            explanation=data.get("explanation"),
        )