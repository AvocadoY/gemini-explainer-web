import asyncio
import logging
import os

from google import genai
from google.genai.errors import APIError

logger = logging.getLogger(__name__)

MODEL = "gemini-3.5-flash-lite"
MAX_CONCURRENT_REQUESTS = 5
MAX_RETRIES = 3
TIME_OUT = 30.0


def get_client() -> genai.Client:
    """Create and return an authenticated Gemini API client.

    Returns:
        An initialized genai.Client instance.

    Raises:
        ValueError: If the GEMINI_API_KEY environment variable is missing or empty.
    """
    api_key = os.getenv("GEMINI_API_KEY", "").strip('"\' ')
    if not api_key:
        raise ValueError("GEMINI_API_KEY environment variable is not set.")
    return genai.Client(api_key=api_key)


def build_prompt(slide: dict[str, str]) -> str:
    """Build an instructional prompt for Gemini from a single slide's data.

    Args:
        slide: A dictionary containing 'title' and 'content' keys for a slide.

    Returns:
        A formatted prompt string requesting a beginner-friendly explanation.
    """
    title = slide.get("title", "")
    content = slide.get("content", "")
    return (
        "Please explain the following slide as if teaching a beginner software developer:\n\n"
        f'"Slide Title: {title}\n\n'
        f'Content:\n{content}"'
    )


async def explain_slide(
    client: genai.Client,
    slide: dict[str, str],
    semaphore: asyncio.Semaphore,
    timeout: float = TIME_OUT,
) -> dict[str, str | None]:
    """Send a single slide to Gemini asynchronously and return it with an explanation.

    Handles rate-limit (429) retries with exponential backoff, request timeouts,
    and per-slide errors without crashing the entire batch.

    Args:
        client: An initialized Gemini API client.
        slide: A dictionary containing 'title' and 'content' keys for the slide.
        semaphore: Concurrency limiter to avoid flooding the API.
        timeout: Maximum seconds to wait for a single API request.

    Returns:
        A dictionary containing the original slide 'title', 'content', and
        the generated 'explanation' (or None if the request failed).
    """
    prompt = build_prompt(slide)
    title = slide.get("title", "Untitled")

    # Limit concurrent API requests using the semaphore
    async with semaphore:
        for attempt in range(MAX_RETRIES):
            try:
                # Enforce a strict timeout per single API call
                response = await asyncio.wait_for(
                    client.aio.models.generate_content(
                        model=MODEL,
                        contents=prompt,
                    ),
                    timeout=timeout,
                )
                return {
                    "title": slide.get("title", ""),
                    "content": slide.get("content", ""),
                    "explanation": response.text,
                }
            except APIError as exc:
                # Retry with exponential backoff (1s, 2s, ...) on rate-limit errors
                if exc.code == 429 and attempt < MAX_RETRIES - 1:
                    wait_time = 2 ** attempt
                    logger.warning(
                        "Rate limited (429) on slide '%s'. Retrying in %ds...",
                        title,
                        wait_time,
                    )
                    await asyncio.sleep(wait_time)
                else:
                    logger.error("API error on slide '%s': %s", title, exc)
                    break
            except asyncio.TimeoutError:
                logger.error("Request timed out after %.1fs on slide '%s'.", timeout, title)
                break
            except Exception as exc:
                logger.error("Unexpected error on slide '%s': %s", title, exc)
                break

    # Fallback result so one failed slide does not crash the full presentation run
    return {
        "title": slide.get("title", ""),
        "content": slide.get("content", ""),
        "explanation": None,
    }


async def explain_all_slides(
    slides: list[dict[str, str]],
    timeout: float = TIME_OUT,
) -> list[dict[str, str | None]]:
    """Generate explanations for all extracted slides concurrently.

    Args:
        slides: A list of slide dictionaries, each with 'title' and 'content'.
        timeout: Maximum seconds to wait per slide request.

    Returns:
        A list of slide dictionaries enriched with an 'explanation' field,
        preserving the original slide order.
    """
    semaphore = asyncio.Semaphore(MAX_CONCURRENT_REQUESTS)
    client = get_client()
    return await asyncio.gather(
        *[explain_slide(client, slide, semaphore, timeout=timeout) for slide in slides]
    )