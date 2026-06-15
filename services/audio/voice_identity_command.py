from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any, Iterable, Mapping


@dataclass(frozen=True, slots=True)
class VoiceIdentityIntent:
    """Structured result for one locally controlled voice-identity command."""

    identity_id: str
    matched_alias: str
    normalized_text: str
    position: int
    score: float
    fuzzy: bool = False


class VoiceIdentityCommandService:
    """Parse explicit voice/persona switch commands without calling an LLM."""

    DEFAULT_ALIASES = {
        "nanny": ("智能保姆", "保姆", "保姆阿姨", "育儿嫂", "看护员", "护理员", "nanny"),
        "mother": ("母亲", "妈妈", "妈咪", "老妈", "娘亲", "mom", "mother"),
        "father": ("父亲", "爸爸", "爹地", "老爸", "爸比", "dad", "father"),
    }
    DEFAULT_SWITCH_PATTERNS = (
        "切换为",
        "切换成",
        "切换到",
        "切换",
        "换成",
        "换为",
        "换到",
        "换一个",
        "改成",
        "改为",
        "改用",
        "变成",
        "设置成",
        "设置为",
        "调成",
        "调到",
        "使用",
        "启用",
        "选择",
        "用",
        "让",
        "来个",
        "来一个",
        "我要",
        "我想用",
    )
    DESCRIPTORS = ("音色", "声音", "声线", "嗓音", "语音", "角色", "身份", "模式", "说话人", "说话")
    WAKE_WORD_PREFIXES = ("小宝助手", "小宝", "宝宝助手", "小度小度")
    _COMPACT_RE = re.compile(r"[\s，,。.!！?？、：:；;“”\"'（）()【】\[\]{}《》<>~～]+")
    _TARGET_FILLERS = (
        "请",
        "帮我",
        "给我",
        "把",
        "这个",
        "一下",
        "一个",
        "的",
        "来",
        "吧",
        "一下子",
    )

    def __init__(
        self,
        identity_keywords: Mapping[str, Iterable[str]] | None = None,
        switch_commands: Iterable[str] | None = None,
        fuzzy_max_distance: int = 1,
    ):
        configured = identity_keywords or {}
        identities = set(self.DEFAULT_ALIASES) | {str(key).strip() for key in configured}
        self.aliases: dict[str, tuple[str, ...]] = {}
        for identity_id in identities:
            values = list(self.DEFAULT_ALIASES.get(identity_id, ()))
            raw_values = configured.get(identity_id, ())
            if isinstance(raw_values, str):
                raw_values = (raw_values,)
            values.extend(str(value).strip() for value in raw_values if str(value).strip())
            normalized = []
            for value in values:
                compact = self.normalize_text(value, strip_wake_word=False)
                if compact and compact not in normalized:
                    normalized.append(compact)
            self.aliases[identity_id] = tuple(sorted(normalized, key=len, reverse=True))

        commands = list(self.DEFAULT_SWITCH_PATTERNS)
        if switch_commands:
            commands.extend(str(value).strip() for value in switch_commands if str(value).strip())
        self.switch_patterns = tuple(
            sorted(
                {self.normalize_text(value, strip_wake_word=False) for value in commands if value},
                key=len,
                reverse=True,
            )
        )
        self.fuzzy_max_distance = max(0, min(2, int(fuzzy_max_distance)))

    @classmethod
    def from_config(cls, identities_config: Mapping[str, Any] | None) -> "VoiceIdentityCommandService":
        config = identities_config or {}
        keywords = config.get("identity_keywords")
        commands = config.get("switch_commands")
        return cls(
            identity_keywords=keywords if isinstance(keywords, Mapping) else None,
            switch_commands=commands if isinstance(commands, Iterable) and not isinstance(commands, str) else None,
            fuzzy_max_distance=int(config.get("fuzzy_max_distance", 1)),
        )

    def detect(self, text: str) -> VoiceIdentityIntent | None:
        compact = self.normalize_text(text)
        if not compact:
            return None

        has_switch_pattern = self._contains_any(compact, self.switch_patterns)
        exact_matches = self._exact_matches(compact)
        for position, alias_length, identity_id, alias in exact_matches:
            if has_switch_pattern or self._has_descriptor_nearby(compact, position, alias_length):
                score = 1.0 if has_switch_pattern else 0.96
                return VoiceIdentityIntent(identity_id, alias, compact, position, score, fuzzy=False)

        if not has_switch_pattern:
            return None

        target, target_position = self._target_segment(compact)
        if not target:
            return None
        fuzzy_matches = self._fuzzy_matches(target)
        if not fuzzy_matches:
            return None

        best = fuzzy_matches[0]
        if len(fuzzy_matches) > 1 and fuzzy_matches[1][0] == best[0] and fuzzy_matches[1][1] != best[1]:
            return None
        score, identity_id, alias, matched_text = best
        return VoiceIdentityIntent(identity_id, matched_text or alias, compact, target_position, score, fuzzy=True)

    def normalize_text(self, text: str, *, strip_wake_word: bool = True) -> str:
        compact = self._COMPACT_RE.sub("", str(text or "").strip().lower())
        if strip_wake_word:
            changed = True
            while compact and changed:
                changed = False
                for prefix in self.WAKE_WORD_PREFIXES:
                    if compact.startswith(prefix):
                        compact = compact[len(prefix) :]
                        changed = True
                        break
        return compact

    def _exact_matches(self, compact: str) -> list[tuple[int, int, str, str]]:
        matches: list[tuple[int, int, str, str]] = []
        for identity_id, aliases in self.aliases.items():
            for alias in aliases:
                position = compact.find(alias)
                if position >= 0:
                    matches.append((position, len(alias), identity_id, alias))
        return sorted(matches, key=lambda item: (item[0], -item[1], item[2]))

    def _has_descriptor_nearby(self, compact: str, position: int, alias_length: int) -> bool:
        start = max(0, position - 3)
        end = min(len(compact), position + alias_length + 5)
        return self._contains_any(compact[start:end], self.DESCRIPTORS)

    def _target_segment(self, compact: str) -> tuple[str, int]:
        positions = []
        for pattern in self.switch_patterns:
            position = compact.rfind(pattern)
            if position >= 0:
                positions.append((position, len(pattern)))
        if not positions:
            return "", 0
        position, length = max(positions)
        target = compact[position + length :]
        for descriptor in self.DESCRIPTORS:
            target = target.replace(descriptor, "")
        for filler in self._TARGET_FILLERS:
            target = target.replace(filler, "")
        return target.strip(), position

    def _fuzzy_matches(self, target: str) -> list[tuple[float, str, str, str]]:
        matches: list[tuple[float, str, str, str]] = []
        for identity_id, aliases in self.aliases.items():
            for alias in aliases:
                if len(alias) < 2:
                    continue
                for candidate in self._candidate_segments(target, len(alias)):
                    distance = self._levenshtein(candidate, alias)
                    if distance > self.fuzzy_max_distance:
                        continue
                    score = 1.0 - (distance / max(len(alias) + 2, len(candidate) + 2))
                    matches.append((round(score, 3), identity_id, alias, candidate))
        return sorted(matches, key=lambda item: (-item[0], -len(item[2]), item[1]))

    @staticmethod
    def _candidate_segments(target: str, alias_length: int) -> tuple[str, ...]:
        candidates = []
        for length in {alias_length - 1, alias_length, alias_length + 1}:
            if length <= 0 or length > len(target):
                continue
            for start in range(0, len(target) - length + 1):
                candidate = target[start : start + length]
                if candidate and candidate not in candidates:
                    candidates.append(candidate)
        if target and target not in candidates:
            candidates.append(target)
        return tuple(candidates)

    @staticmethod
    def _levenshtein(left: str, right: str) -> int:
        if left == right:
            return 0
        if not left:
            return len(right)
        if not right:
            return len(left)
        previous = list(range(len(right) + 1))
        for row_index, left_char in enumerate(left, start=1):
            current = [row_index]
            for column_index, right_char in enumerate(right, start=1):
                current.append(
                    min(
                        current[-1] + 1,
                        previous[column_index] + 1,
                        previous[column_index - 1] + (left_char != right_char),
                    )
                )
            previous = current
        return previous[-1]

    @staticmethod
    def _contains_any(text: str, patterns: Iterable[str]) -> bool:
        return any(pattern and pattern in text for pattern in patterns)
