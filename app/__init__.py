"""Application assembly package."""

from app.container import BabyAgentContainer, build_container
from app.lifecycle import BabyAgentSystem

__all__ = ["BabyAgentContainer", "BabyAgentSystem", "build_container"]
