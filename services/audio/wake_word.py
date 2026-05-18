from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable


WAKE_STRIP_CHARS = " ，,。.!！?？、;；:：~～…“”\"'‘’（）()[]【】{}<>《》"


@dataclass(frozen=True)
class NormalizedText:
    text: str
    index_map: tuple[int, ...]


@dataclass(frozen=True)
class WakeWordMatch:
    matched: bool
    command: str = ""
    wake_word: str = ""
    normalized_text: str = ""
    normalized_wake_word: str = ""
    distance: int = 0
    start: int = -1
    reason: str = "no_match"


def normalize_wake_text(text: str) -> NormalizedText:
    normalized_chars: list[str] = []
    index_map: list[int] = []
    normalized = unicodedata.normalize("NFKC", str(text or "")).lower()
    for index, char in enumerate(normalized):
        if char.isspace() or unicodedata.category(char).startswith("P"):
            continue
        if char in WAKE_STRIP_CHARS:
            continue
        normalized_chars.append(char)
        index_map.append(index)
    return NormalizedText("".join(normalized_chars), tuple(index_map))


def load_wake_words(config_path: str | Path, voice_config: dict) -> list[str]:
    words = [voice_config.get("wake_word", "小宝助手")]
    try:
        wake_words_path = voice_config.get("wake_words_path", "config/wake_words.json")
        config_dir = Path(config_path).resolve().parent
        wake_words_file = Path(wake_words_path).expanduser()
        if not wake_words_file.is_absolute():
            wake_words_file = config_dir / wake_words_file
        if wake_words_file.exists():
            with wake_words_file.open("r", encoding="utf-8") as handle:
                wake_words = json.load(handle)
            words.extend(wake_words.get("aliases", []))
            primary = wake_words.get("primary")
            if primary:
                words.append(primary)
    except Exception:
        pass

    seen: set[str] = set()
    result: list[str] = []
    for word in words:
        word = str(word or "").strip()
        if word and word not in seen:
            seen.add(word)
            result.append(word)
    return result or ["小宝助手"]


def _levenshtein_distance(left: str, right: str, max_distance: int) -> int:
    if left == right:
        return 0
    if abs(len(left) - len(right)) > max_distance:
        return max_distance + 1

    previous = list(range(len(right) + 1))
    for i, l_char in enumerate(left, 1):
        current = [i]
        row_min = current[0]
        for j, r_char in enumerate(right, 1):
            cost = 0 if l_char == r_char else 1
            value = min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + cost)
            current.append(value)
            row_min = min(row_min, value)
        if row_min > max_distance:
            return max_distance + 1
        previous = current
    return previous[-1]


class WakeWordMatcher:
    def __init__(
        self,
        wake_words: Iterable[str],
        *,
        max_prefix_chars: int = 4,
        fuzzy_distance: int = 1,
    ):
        self.wake_words = [str(word or "").strip() for word in wake_words if str(word or "").strip()]
        self.max_prefix_chars = max(0, int(max_prefix_chars))
        self.fuzzy_distance = max(0, int(fuzzy_distance))
        self._normalized_words = [
            (word, normalize_wake_text(word).text)
            for word in self.wake_words
            if normalize_wake_text(word).text
        ]

    def match(self, text: str) -> WakeWordMatch:
        source = str(text or "").strip()
        normalized = normalize_wake_text(source)
        if not source or not normalized.text:
            return WakeWordMatch(False, normalized_text=normalized.text, reason="empty")

        exact = self._find_exact(source, normalized)
        if exact.matched:
            return exact

        return self._find_fuzzy(source, normalized)

    def _find_exact(self, source: str, normalized: NormalizedText) -> WakeWordMatch:
        for wake_word, normalized_wake_word in self._normalized_words:
            start = normalized.text.find(normalized_wake_word)
            if start == -1 or start > self.max_prefix_chars:
                continue
            return WakeWordMatch(
                True,
                command=self._extract_command(source, normalized, start, len(normalized_wake_word)),
                wake_word=wake_word,
                normalized_text=normalized.text,
                normalized_wake_word=normalized_wake_word,
                start=start,
                reason="exact",
            )
        return WakeWordMatch(False, normalized_text=normalized.text, reason="no_exact")

    def _find_fuzzy(self, source: str, normalized: NormalizedText) -> WakeWordMatch:
        if self.fuzzy_distance <= 0:
            return WakeWordMatch(False, normalized_text=normalized.text, reason="fuzzy_disabled")

        for wake_word, normalized_wake_word in self._normalized_words:
            size = len(normalized_wake_word)
            if size <= 1:
                continue
            last_start = min(self.max_prefix_chars, max(0, len(normalized.text) - size))
            for start in range(last_start + 1):
                candidate = normalized.text[start:start + size]
                if len(candidate) < max(2, size - self.fuzzy_distance):
                    continue
                distance = _levenshtein_distance(candidate, normalized_wake_word, self.fuzzy_distance)
                if distance <= self.fuzzy_distance:
                    return WakeWordMatch(
                        True,
                        command=self._extract_command(source, normalized, start, size),
                        wake_word=wake_word,
                        normalized_text=normalized.text,
                        normalized_wake_word=normalized_wake_word,
                        distance=distance,
                        start=start,
                        reason="fuzzy",
                    )
        return WakeWordMatch(False, normalized_text=normalized.text, reason="no_fuzzy")

    @staticmethod
    def _extract_command(source: str, normalized: NormalizedText, start: int, wake_length: int) -> str:
        if not normalized.index_map:
            return ""
        end_norm = min(len(normalized.index_map) - 1, start + wake_length - 1)
        command_start = normalized.index_map[end_norm] + 1
        return re.sub(r"^[\s，,。.!！?？、;；:：]+", "", source[command_start:]).strip(WAKE_STRIP_CHARS)
