"""Google Gen AI Files API uploads and best-effort cleanup."""

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from instagram_organizer.domain.exceptions import AnalysisError


@dataclass(slots=True)
class UploadedFiles:
    items: list[Any]


class GeminiFilesApiClient:
    def __init__(self, files: Any) -> None:
        self._files = files

    def upload_paths(self, image_paths: Sequence[Path]) -> UploadedFiles:
        uploaded = UploadedFiles([])
        try:
            for path in image_paths:
                uploaded.items.append(self._files.upload(file=path))
        except Exception as exc:
            self.delete_uploaded_files(uploaded)
            raise AnalysisError('Gemini Files API upload failed') from exc
        return uploaded

    def delete_uploaded_files(self, uploaded: UploadedFiles) -> None:
        for item in uploaded.items:
            try:
                self._files.delete(name=item.name)
            except Exception:
                continue
