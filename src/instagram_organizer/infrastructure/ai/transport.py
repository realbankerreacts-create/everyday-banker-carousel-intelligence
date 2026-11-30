"""Shared Google Gen AI transport for multimodal requests."""

from pathlib import Path

from google import genai
from google.genai import types
from PIL import Image


def create_client(api_key: str) -> genai.Client:
    return genai.Client(
        api_key=api_key,
        vertexai=False,
        http_options=types.HttpOptions(
            timeout=120_000, retry_options=types.HttpRetryOptions(attempts=1)
        ),
    )


def image_part(path: Path) -> types.Part:
    with Image.open(path) as image:
        mime_type = Image.MIME.get(image.format or '')
    if mime_type not in {'image/jpeg', 'image/png', 'image/webp', 'image/heic', 'image/heif'}:
        from io import BytesIO

        with Image.open(path) as image, BytesIO() as buffer:
            image.convert('RGB').save(buffer, format='PNG')
            return types.Part.from_bytes(data=buffer.getvalue(), mime_type='image/png')
    return types.Part.from_bytes(data=path.read_bytes(), mime_type=mime_type)
