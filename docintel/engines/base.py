"""Common interface every OCR engine implements, so engines are interchangeable."""
from __future__ import annotations

from abc import ABC, abstractmethod

import numpy as np

from ..models import PageOCR


class EngineUnavailable(RuntimeError):
    """The engine cannot run here (not installed, no API key, ...)."""


class OCREngine(ABC):
    name: str = "base"

    @abstractmethod
    def read(self, image: np.ndarray, page: int) -> PageOCR:
        """Read one cleaned grayscale page image and return words with boxes and confidence."""

    def close(self) -> None:  # optional
        pass
