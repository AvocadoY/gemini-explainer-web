# Gemini-Explainer

A modular, distributed presentation analysis system powered by Google Gemini. Users upload `.pptx` files via a REST API, a background worker processes each slide asynchronously and saves structured JSON explanations atomically, and an installable Python client library enables programmatic integration.

## System Architecture

The system follows a decoupled, file-based producer-consumer pattern via a shared workspace (`shared_data/`):

1. **Web API (`web_api/`)**: A Flask application exposing `/upload` and `/status/<uid>` endpoints. Stores uploaded presentations using the contract `{uid}__{timestamp}__{original_filename}` and logs daily rotating events.
2. **Background Explainer (`explainer/`)**: A polling worker that monitors `shared_data/uploads/`, extracts slide text with `python-pptx`, queries the Gemini API with retry resilience, and writes outputs atomically to `shared_data/outputs/{uid}.json`.
3. **Python Client (`client/`)**: An installable package (`gemini-explainer-client`) providing a `Client` wrapper and a `Status` dataclass for uploading files and polling results.
4. **System Tests (`tests/`)**: End-to-end `pytest` integration tests verifying the full upload-to-explanation lifecycle and worker idempotency.

## Project Structure

    gemini-explainer-web/
    ├── client/                     # Installable Python client package
    │   ├── gemini_explainer_client/
    │   │   ├── __init__.py
    │   │   └── client.py
    │   └── pyproject.toml
    ├── explainer/                  # Background presentation processor
    │   ├── __init__.py
    │   ├── gemini_client.py
    │   ├── pptx_parser.py
    │   └── worker.py
    ├── web_api/                    # Flask REST API
    │   ├── __init__.py
    │   └── app.py
    ├── tests/                      # Automated E2E system tests
    │   └── test_system.py
    ├── shared_data/                # Runtime communication directory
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

3. **Set your Gemini API key:**

        # Windows CMD:
        set GEMINI_API_KEY=your_api_key_here
        # PowerShell:
        $env:GEMINI_API_KEY="your_api_key_here"
        # macOS/Linux:
        export GEMINI_API_KEY="your_api_key_here"

## Running the System

Open two separate terminals (with the virtual environment activated in both):

* **Terminal 1 — Start the Web API:**

        python -m web_api.app

* **Terminal 2 — Start the Background Worker:**

        python -m explainer.worker

### Example Usage with the Python Client

    import time
    from gemini_explainer_client import Client

    client = Client(base_url="http://127.0.0.1:5000")
    uid = client.upload("presentation.pptx")

    while True:
        status = client.status(uid)
        if status.is_done():
            print(status.explanation)
            break
        time.sleep(2)

## Running Tests

Ensure `GEMINI_API_KEY` is set in your terminal, then run:

    python -m pytest -v