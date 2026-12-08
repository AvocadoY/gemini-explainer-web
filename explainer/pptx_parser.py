import re
from pathlib import Path
from pptx import Presentation
from pptx.exc import PackageNotFoundError
from pptx.presentation import Presentation as PresentationType


def sanitize_text(text: str) -> str:
    """Clean weird whitespace, extra spaces, and redundant blank lines from text.

    Args:
        text: The raw string extracted from a presentation shape.

    Returns:
        A cleaned string with normalized spaces and no empty lines.
    """
    # Replace non-breaking spaces and tabs with regular spaces
    text = text.replace("\xa0", " ").replace("\t", " ")
    # Collapse multiple spaces within lines
    lines = [re.sub(r" +", " ", line).strip() for line in text.splitlines()]
    # Remove empty lines
    non_empty_lines = [line for line in lines if line]
    return "\n".join(non_empty_lines)


def load_presentation(pptx_path: str) -> PresentationType:
    """Validate that the file exists and load it as a PowerPoint presentation.

    Args:
        pptx_path: The file path to the .pptx presentation.

    Returns:
        A loaded Presentation object.

    Raises:
        FileNotFoundError: If the specified file does not exist.
        ValueError: If the file is not a valid or readable .pptx presentation.
    """
    path = Path(pptx_path)
    if not path.is_file():
        raise FileNotFoundError(f"Presentation file not found: {pptx_path}")

    try:
        return Presentation(pptx_path)
    except PackageNotFoundError as exc:
        raise ValueError(f"Invalid or corrupted .pptx file: {pptx_path}") from exc


def extract_slides_text(pptx_path: str) -> list[dict[str, str]]:
    """Parse a PowerPoint (.pptx) file and extract cleaned text per slide.

    Skips slides that contain no text in either the title or body shapes.

    Args:
        pptx_path: The file path to the .pptx presentation.

    Returns:
        A list of dictionaries, where each dictionary represents a non-empty
        slide with 'title' and 'content' string keys.
    """
    pptx_file = load_presentation(pptx_path)
    slides_data: list[dict[str, str]] = []

    for slide in pptx_file.slides:
        title_text = ""
        body_parts = []

        # Extract title if present
        if slide.shapes.title and slide.shapes.title.has_text_frame:
            title_text = sanitize_text(slide.shapes.title.text_frame.text)

        # Extract text from all shapes (skipping the title shape to avoid duplication)
        for shape in slide.shapes:
            if not shape.has_text_frame:
                continue
            if slide.shapes.title and shape == slide.shapes.title:
                continue

            cleaned = sanitize_text(shape.text_frame.text)
            if cleaned:
                body_parts.append(cleaned)

        full_body = "\n".join(body_parts)

        # Skip slides that contain no text at all
        if not title_text and not full_body:
            continue

        slides_data.append({
            "title": title_text,
            "content": full_body,
        })

    return slides_data


if __name__ == "__main__":
    pptx_path = "test.pptx"
    print(extract_slides_text(pptx_path))