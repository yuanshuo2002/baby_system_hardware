from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

import cv2


@dataclass(frozen=True)
class AIDetection:
    label: str
    confidence: float
    box: tuple[int, int, int, int]
    extra: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        x, y, w, h = self.box
        return {
            "label": self.label,
            "confidence": self.confidence,
            "box": {"x": x, "y": y, "width": w, "height": h},
            "extra": self.extra or {},
        }


class AIEngine(Protocol):
    """AI layer contract: image in, detections out, no database or HTTP."""

    def detect(self, image) -> list[AIDetection]:
        ...


class OpenCvFaceAIEngine:
    """Small default detector for factory-side smoke tests.

    Production model teams can replace this class as long as they keep the
    AIEngine contract: no network calls and no database writes.
    """

    def __init__(self) -> None:
        cascade_path = cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
        self._cascade = cv2.CascadeClassifier(cascade_path)

    def detect(self, image) -> list[AIDetection]:
        if image is None or self._cascade.empty():
            return []
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        faces = self._cascade.detectMultiScale(gray, 1.1, 4)
        return [
            AIDetection(label="face", confidence=1.0, box=(int(x), int(y), int(w), int(h)))
            for x, y, w, h in faces
        ]
