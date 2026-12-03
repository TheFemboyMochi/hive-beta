"""Image input for the reasoner. Reads a file into an OpenAI image part."""

from __future__ import annotations

import base64
from pathlib import Path

MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}
MAX_BYTES = 8 * 1024 * 1024


def encode_image(path: str) -> dict:
    """Return an image_url content part, or raise with a readable reason."""
    file = Path(path).expanduser()
    if not file.is_file():
        raise FileNotFoundError(f"No image at {file}")
    mime = MIME.get(file.suffix.lower())
    if mime is None:
        raise ValueError(f"Unsupported image type: {file.suffix or '(none)'}")
    data = file.read_bytes()
    if not data:
        raise ValueError(f"Image is empty: {file}")
    if len(data) > MAX_BYTES:
        raise ValueError(f"Image is {len(data)} bytes, over the {MAX_BYTES} limit")
    encoded = base64.b64encode(data).decode("ascii")
    return {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{encoded}"}}
