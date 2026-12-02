"""Placeholder for a cloud vision reader (Gemini, Document AI, Azure, Textract).

Left unimplemented on purpose: the API integration is added later. To add one:

1. Subclass OCREngine, set `name`.
2. In `read()`, send the page image and return a PageOCR. If the provider returns no
   coordinates, return one Word per table row/cell with estimated boxes, or implement
   `read_records()` in the profile instead.
3. Register it in `docintel/engines/__init__.py`.

Rules any cloud reader must follow (see README): transcribe only, never "fix" or infer;
"unreadable" is a valid answer; free tiers are for anonymised test data only.
"""
from __future__ import annotations

import os

import numpy as np

from ..models import PageOCR
from .base import EngineUnavailable, OCREngine


class CloudVisionEngine(OCREngine):
    name = "cloud"

    def __init__(self) -> None:
        if not os.environ.get("DOCINTEL_CLOUD_API_KEY"):
            raise EngineUnavailable("no cloud API key configured (DOCINTEL_CLOUD_API_KEY)")
        raise EngineUnavailable("cloud reader not implemented yet")

    def read(self, image: np.ndarray, page: int) -> PageOCR:  # pragma: no cover
        raise NotImplementedError
