# Gemini-Explainer

A modular, distributed presentation analysis system powered by Google Gemini. Users upload `.pptx` files via a REST API (anonymously or associated with an email address), metadata and task states are tracked in an SQLite database via SQLAlchemy ORM, a background worker processes each slide asynchronously and saves structured JSON explanations atomically, and an installable Python client library enables programmatic integration.

## System Architecture

The system follows a decoupled, database-backed producer-consumer pattern:

1. **Database & ORM (`db/`)**: An SQLite database (`db/gemini_explainer.db`) modeled with SQLAlchemy 2.0 (`User` and `Upload` tables with cascade deletion and status tracking: `pending`, `processing`, `done`, `failed`).
2. **Web API (`web_api/`)**: A Flask application exposing `/upload`, `/status` (by `uid` or `email` + `filename`), and `/history` endpoints. Validates user emails, persists metadata in the database, saves raw files as `shared_data/uploads/{uid}.pptx`, and logs daily rotating events.
3. **Background Explainer (`explainer/`)**: A polling worker that queries the database for `pending` uploads, transitions status states, extracts slide text with `python-pptx`, queries the Gemini API with retry resilience, and writes outputs atomically to `shared_data/outputs/{uid}.json`.
4. **Python Client (`client/`)**: An installable package (`gemini-explainer-client`) providing a `Client` wrapper and a `Status` dataclass for uploading files, checking status, and retrieving user upload history.
5. **System Tests (`tests/`)**: End-to-end `pytest` integration tests verifying ORM relationships, API validation, failure handling, and the full upload-to-explanation lifecycle.

## Project Structure

    gemini-explainer-web/
    ├── client/                     # Installable Python client package
    │   ├── gemini_explainer_client/
    │   │   ├── __init__.py
    │   │   └── client.py
    │   └── pyproject.toml
    ├── db/                         # SQLite database engine, ORM models, and init script
    │   ├── __init__.py
    │   ├── database.py
    │   ├── init_db.py
    │   └── models.py
    ├── explainer/                  # Background presentation processor
    │   ├── __init__.py
    │   ├── gemini_client.py
    │   ├── pptx_parser.py
    │   └── worker.py
    ├── web_api/                    # Flask REST API
    │   ├── __init__.py
    │   └── app.py
    ├── tests/                      # Automated E2E and ORM tests
    │   └── test_system.py
    ├── shared_data/                # Runtime file storage ({uid}.pptx / {uid}.json)
    │   ├── uploads/
    │   └── outputs/
    ├── requirements.txt
    └── README.md

## Setup & Installation

1. **Clone the repository and create a virtual environment:**

        python -m venv venv
        # Windows:
        venv\Scripts\activate
        # macOS/Linux:
        source venv/bin/activate

2. **Install dependencies and the local client package:**

        pip install -r requirements.txt

3. **Initialize the SQLite database (optional — also created automatically on startup):**

        python -m db.init_db

4. **Set your Gemini API key:**

        # Windows CMD:
        set GEMINI_API_KEY=your_api_key_here
        # PowerShell:
        $env:GEMINI_API_KEY="your_api_key_here"
        # macOS/Linux:
        export GEMINI_API_KEY="your_api_key_here"

## Running the System

Open two separate terminals (with the virtual environment activated in both):

- **Terminal 1 — Start the Web API:**

        python -m web_api.app

- **Terminal 2 — Start the Background Worker:**

        python -m explainer.worker

### Example Usage with the Python Client

    import time
    from gemini_explainer_client import Client

    client = Client(base_url="http://127.0.0.1:5000")

    # Upload with an optional email (or omit email for an anonymous upload)
    uid = client.upload("presentation.pptx", email="user@example.com")

    while True:
        # Query status by UID or by (email, filename)
        status = client.status(uid)
        if status.is_done():
            print(status.explanation)
            break
        time.sleep(2)

    # Retrieve all past uploads for a user
    past_uploads = client.history("user@example.com")
    print(past_uploads)

## Running Tests

Ensure `GEMINI_API_KEY` is set in your terminal, then run:

    python -m pytest -v