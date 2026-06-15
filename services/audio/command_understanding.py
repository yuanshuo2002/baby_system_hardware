from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any, Iterable

from .voice_identity_command import VoiceIdentityCommandService


@dataclass(frozen=True, slots=True)
class VoiceAction:
    """ASR 文本理解后的边缘可控动作。"""

    action: str
    domain: str = "music"
    scene: str | None = None
    index: int | None = None
    value: int | None = None
    target: str | None = None
    raw: str = ""
    text_span: str = ""
    score: float = 1.0

    def to_command_dict(self) -> dict[str, Any]:
        command: dict[str, Any] = {"action": self.action}
        if self.scene is not None:
            command["scene"] = self.scene
        if self.index is not None:
            command["index"] = self.index
        if self.value is not None:
            command["value"] = self.value
        if self.target is not None:
            command["target"] = self.target
        if self.raw:
            command["raw"] = self.raw
        return command


@dataclass(frozen=True, slots=True)
class CommandUnderstandingResult:
    raw_text: str
    normalized_text: str
    actions: list[VoiceAction]

    @property
    def handled(self) -> bool:
        return bool(self.actions)

    def to_command_dicts(self) -> list[dict[str, Any]]:
        return [action.to_command_dict() for action in self.actions]


@dataclass(frozen=True, slots=True)
class _ActionCandidate:
    position: int
    priority: int
    action: VoiceAction


class CommandUnderstandingService:
    """把 ASR 文本解析成可审计、可限制的本地动作列表。"""

    DEFAULT_ALLOWED_ACTIONS = frozenset(
        {
            "tell_story",
            "open_cloud",
            "play_cloud",
            "download_cloud",
            "upload_cloud",
            "play_scene",
            "stop",
            "pause",
            "resume",
            "next",
            "previous",
            "volume_down",
            "volume_up",
            "volume_set",
            "volume_min",
            "volume_max",
            "switch_identity",
        }
    )

    WAKE_WORD_PREFIXES = ("小宝助手", "小宝", "宝宝助手", "小度小度", "智能保姆")
    _COMPACT_RE = re.compile(r"[\s，,。.!！?？、：:；;“”\"'（）()【】\[\]{}《》<>~～]+")
    _NUMBER_TEXT = r"\d{1,3}|[零〇一二两三四五六七八九十百]+"

    _REPLACEMENTS = {
        "播方": "播放",
        "播访": "播放",
        "播房": "播放",
        "第1手": "第1首",
        "第2手": "第2首",
        "第3手": "第3首",
        "第4手": "第4首",
        "第5手": "第5首",
        "上一手": "上一首",
        "下一手": "下一首",
        "暂停一下": "暂停",
        "停一下": "暂停",
        "别播了": "停止播放",
        "不要播了": "停止播放",
        "不要放了": "停止播放",
        "关掉音乐": "停止播放",
    }

    _SLEEP_SCENE_KEYWORDS = (
        "睡眠音乐",
        "睡眠",
        "睡觉音乐",
        "sleep",
        "睡觉",
        "哄睡",
        "白噪音",
        "安抚",
        "催眠",
        "摇篮曲",
        "晚安",
    )
    _PLAY_SCENE_KEYWORDS = (
        "玩耍音乐",
        "玩耍",
        "游戏音乐",
        "play",
        "播放儿歌",
        "儿歌",
        "开心",
        "活泼",
        "热闹",
        "欢乐",
        "蹦跳",
    )
    _LEARN_SCENE_KEYWORDS = (
        "学习音乐",
        "学习",
        "学习文件夹",
        "learn",
        "learn文件夹",
        "认字",
        "启蒙",
        "早教",
        "知识",
    )

    _PAUSE_PATTERNS = ("暂停", "先暂停", "暂停播放", "等一下", "先别放")
    _STOP_PATTERNS = (
        "停止",
        "停止播放",
        "别放",
        "别播放",
        "别播",
        "不要放",
        "不要播",
        "关掉",
        "关了",
        "关音乐",
        "关闭音乐",
        "关闭播放",
        "退出音乐",
        "结束播放",
        "结束音乐",
    )
    _NEXT_PATTERNS = (
        "下一首",
        "下首",
        "切下一首",
        "切换下一首",
        "跳下一首",
        "换下一首",
        "换一首",
        "换首歌",
        "换首",
        "换个歌",
        "换个歌曲",
        "换一个",
        "换一下",
        "换一换",
        "换掉",
        "再换一首",
        "再来一首",
        "另换一首",
        "另一首",
        "下一曲",
        "下一个",
        "切歌",
        "跳过",
        "过掉",
        "不要这首",
        "这首不要",
        "这首算了",
        "换别的",
        "来个别的",
        "别的歌",
        "别的音乐",
        "不好听",
        "这个不好听",
        "这歌不好听",
        "不喜欢这首",
        "这首不喜欢",
        "这首不好听",
        "难听",
    )
    _PREVIOUS_PATTERNS = (
        "上一首",
        "上首",
        "切上一首",
        "切换上一首",
        "换上一首",
        "上一曲",
        "上一个",
        "前一首",
        "前一个",
        "返回上一首",
        "回到上一首",
    )
    _RESUME_PATTERNS = ("继续", "继续播放", "继续听", "继续放", "恢复", "恢复播放", "接着", "接着放", "接着播放", "重新播放")
    _PLAY_PATTERNS = (
        "播放",
        "播音乐",
        "播放音乐",
        "放音乐",
        "放歌",
        "放一首",
        "放首",
        "放点音乐",
        "放点歌",
        "来一首",
        "来首",
        "来点音乐",
        "来点歌",
        "播一首",
        "播首",
        "想听",
        "我要听",
        "听歌",
        "听音乐",
        "听一首",
    )
    _MEMORY_QUERY_PATTERNS = (
        "记录",
        "长记忆",
        "记忆",
        "之前",
        "以前",
        "最近",
        "上次",
        "一次",
        "什么时间",
        "什么时候",
        "几点",
        "多久",
        "有没有",
        "是否有",
        "是什么状态",
        "什么状态",
        "状态是什么",
        "风险记录",
        "危险记录",
        "哭闹记录",
        "睡眠记录",
    )
    _SCENE_MEDIA_PATTERNS = (
        "睡眠音乐",
        "睡觉音乐",
        "玩耍音乐",
        "游戏音乐",
        "学习音乐",
        "白噪音",
        "摇篮曲",
        "儿歌",
    )
    _ORDINAL_SELECT_VERBS = (
        "播放",
        "播",
        "放",
        "听",
        "来",
        "切",
        "切换",
        "换",
        "换到",
        "跳",
        "跳到",
        "转",
        "转到",
        "选",
        "选到",
        "切到",
        "放到",
        "播到",
    )

    _VOLUME_DOWN_PATTERNS = (
        "声音低一些",
        "声音低一点",
        "声音低点",
        "声音小一些",
        "声音小一点",
        "声音小点",
        "小声一点",
        "小声一些",
        "小声点",
        "音量低一些",
        "音量低一点",
        "音量低点",
        "音量小一些",
        "音量小一点",
        "音量小点",
        "降低音量",
        "调低音量",
        "音量调低",
        "声音调低",
        "调小音量",
        "调小声音",
        "音量调小",
        "声音调小",
        "音量降低",
        "声音降低",
        "调低声音",
        "降低声音",
        "声音太大",
        "音量太大",
        "声音放低",
        "音量放低",
        "小一点声",
        "小一些声",
        "小点声",
        "小点声音",
        "轻一点",
        "轻点",
        "太吵",
        "太响",
        "别这么大声",
        "不要这么大声",
    )
    _VOLUME_UP_PATTERNS = (
        "声音高一些",
        "声音高一点",
        "声音高点",
        "声音大一些",
        "声音大一点",
        "声音大点",
        "大声一点",
        "大声一些",
        "大声点",
        "音量高一些",
        "音量高一点",
        "音量高点",
        "音量大一些",
        "音量大一点",
        "音量大点",
        "提高音量",
        "调高音量",
        "调大音量",
        "音量调高",
        "声音调高",
        "音量调大",
        "声音调大",
        "音量提高",
        "声音提高",
        "调高声音",
        "调大声音",
        "声音太小",
        "音量太小",
        "声音放大",
        "音量放大",
        "大一点声",
        "大一些声",
        "大点声",
        "大点声音",
        "响一点",
        "响点",
        "听不清",
    )
    _VOLUME_MIN_PATTERNS = ("最小音量", "音量最小", "声音最小", "最小声", "最低音量", "声音最低")
    _VOLUME_MAX_PATTERNS = ("最大音量", "音量最大", "声音最大", "最大声", "最高音量", "声音最高")

    def __init__(
        self,
        allowed_actions: Iterable[str] | None = None,
        max_actions: int = 4,
        identity_command_service: VoiceIdentityCommandService | None = None,
    ):
        self.allowed_actions = frozenset(allowed_actions or self.DEFAULT_ALLOWED_ACTIONS)
        self.max_actions = max(1, int(max_actions))
        self.identity_command_service = identity_command_service

    def understand(self, text: str, default_scene: str = "sleep") -> CommandUnderstandingResult:
        raw_text = (text or "").strip()
        compact = self.normalize_text(raw_text)
        if not compact:
            return CommandUnderstandingResult(raw_text=raw_text, normalized_text="", actions=[])

        candidates: list[_ActionCandidate] = []
        candidates.extend(self._identity_candidates(compact, raw_text))
        candidates.extend(self._music_candidates(compact, raw_text, default_scene))
        candidates.extend(self._volume_candidates(compact, raw_text))
        actions = self._select_actions(candidates)
        return CommandUnderstandingResult(raw_text=raw_text, normalized_text=compact, actions=actions)

    def should_bypass_direct_command(self, text: str) -> bool:
        """Return True when the utterance should be handled by LLM/context QA, not direct device control."""

        compact = self.normalize_text(text)
        return self._is_context_query(compact)

    def normalize_text(self, text: str) -> str:
        compact = self._COMPACT_RE.sub("", (text or "").strip().lower())
        changed = True
        while changed and compact:
            changed = False
            for wake_word in self.WAKE_WORD_PREFIXES:
                if compact.startswith(wake_word):
                    compact = compact[len(wake_word) :]
                    changed = True
                    break
        for old, new in self._REPLACEMENTS.items():
            compact = compact.replace(old, new)
        return compact

    def _identity_candidates(self, compact: str, raw_text: str) -> list[_ActionCandidate]:
        if self.identity_command_service is None:
            return []
        intent = self.identity_command_service.detect(raw_text or compact)
        if intent is None:
            return []
        return [
            self._candidate(
                intent.position,
                5,
                "switch_identity",
                raw_text,
                intent.matched_alias,
                domain="identity",
                target=intent.identity_id,
            )
        ]

    def _music_candidates(self, compact: str, raw_text: str, default_scene: str) -> list[_ActionCandidate]:
        candidates: list[_ActionCandidate] = []
        ordinal = self._parse_music_ordinal(compact)
        index = ordinal[0] if ordinal else None
        ordinal_pos = ordinal[1] if ordinal else -1
        scene = self._infer_scene(compact, default_scene)

        if self._is_story_command(compact):
            pos = self._first_position(compact, ("故事", "睡前故事", "哄睡故事"))
            candidates.append(self._candidate(pos, 10, "tell_story", raw_text, "故事"))

        if self._contains_any(compact, ("云端", "云音乐", "在线音乐")):
            candidates.extend(self._cloud_candidates(compact, raw_text, scene, index))

        candidates.extend(self._literal_candidates(compact, raw_text, "pause", self._PAUSE_PATTERNS, priority=30))
        candidates.extend(self._literal_candidates(compact, raw_text, "stop", self._STOP_PATTERNS, priority=20))
        candidates.extend(self._literal_candidates(compact, raw_text, "next", self._NEXT_PATTERNS, priority=40))
        candidates.extend(self._literal_candidates(compact, raw_text, "previous", self._PREVIOUS_PATTERNS, priority=40))
        candidates.extend(self._literal_candidates(compact, raw_text, "resume", self._RESUME_PATTERNS, priority=50))

        has_exclusive_music_action = any(
            candidate.action.action
            in {
                "tell_story",
                "open_cloud",
                "play_cloud",
                "download_cloud",
                "upload_cloud",
                "pause",
                "stop",
                "next",
                "previous",
                "resume",
            }
            for candidate in candidates
        )
        if not has_exclusive_music_action and self._should_play_scene(compact, default_scene, scene, index):
            pos = self._first_position(compact, self._PLAY_PATTERNS)
            if pos < 0:
                pos = self._first_scene_position(compact)
            if pos < 0:
                pos = ordinal_pos
            candidates.append(
                self._candidate(
                    pos if pos >= 0 else 0,
                    60,
                    "play_scene",
                    raw_text,
                    "播放",
                    scene=scene,
                    index=index,
                )
            )

        return candidates

    def _cloud_candidates(self, compact: str, raw_text: str, scene: str, index: int | None) -> list[_ActionCandidate]:
        specs = (
            ("open_cloud", ("打开", "跳转", "网页", "页面"), 15),
            ("download_cloud", ("下载", "保存到本地", "缓存"), 16),
            ("upload_cloud", ("上传", "传到云端", "同步到云端"), 17),
            ("play_cloud", ("选择", "播放", "来一首", "放一首"), 18),
        )
        candidates: list[_ActionCandidate] = []
        for action, patterns, priority in specs:
            pos = self._first_position(compact, patterns)
            if pos >= 0:
                candidates.append(self._candidate(pos, priority, action, raw_text, patterns[0], scene=scene, index=index))
        return candidates

    def _volume_candidates(self, compact: str, raw_text: str) -> list[_ActionCandidate]:
        candidates: list[_ActionCandidate] = []
        for pos, value, span in self._volume_set_matches(compact):
            candidates.append(
                self._candidate(pos, 70, "volume_set", raw_text, span, domain="volume", value=max(10, min(100, value)))
            )

        candidates.extend(
            self._literal_candidates(
                compact,
                raw_text,
                "volume_min",
                self._VOLUME_MIN_PATTERNS,
                priority=71,
                domain="volume",
                value=20,
            )
        )
        candidates.extend(
            self._literal_candidates(
                compact,
                raw_text,
                "volume_max",
                self._VOLUME_MAX_PATTERNS,
                priority=71,
                domain="volume",
                value=100,
            )
        )

        has_absolute_volume = any(
            candidate.action.action in {"volume_set", "volume_min", "volume_max"} for candidate in candidates
        )
        if not has_absolute_volume:
            candidates.extend(
                self._literal_candidates(
                    compact,
                    raw_text,
                    "volume_down",
                    self._VOLUME_DOWN_PATTERNS,
                    priority=80,
                    domain="volume",
                )
            )
            candidates.extend(
                self._literal_candidates(
                    compact,
                    raw_text,
                    "volume_up",
                    self._VOLUME_UP_PATTERNS,
                    priority=80,
                    domain="volume",
                )
            )
        return candidates

    def _literal_candidates(
        self,
        compact: str,
        raw_text: str,
        action: str,
        patterns: Iterable[str],
        *,
        priority: int,
        domain: str = "music",
        scene: str | None = None,
        index: int | None = None,
        value: int | None = None,
    ) -> list[_ActionCandidate]:
        candidates: list[_ActionCandidate] = []
        for pattern in patterns:
            start = compact.find(pattern)
            if start >= 0:
                candidates.append(
                    self._candidate(
                        start,
                        priority,
                        action,
                        raw_text,
                        pattern,
                        domain=domain,
                        scene=scene,
                        index=index,
                        value=value,
                    )
                )
        return candidates

    def _candidate(
        self,
        position: int,
        priority: int,
        action: str,
        raw_text: str,
        text_span: str,
        *,
        domain: str = "music",
        scene: str | None = None,
        index: int | None = None,
        value: int | None = None,
        target: str | None = None,
    ) -> _ActionCandidate:
        return _ActionCandidate(
            position=max(0, position),
            priority=priority,
            action=VoiceAction(
                action=action,
                domain=domain,
                scene=scene,
                index=index,
                value=value,
                target=target,
                raw=raw_text,
                text_span=text_span,
            ),
        )

    def _select_actions(self, candidates: list[_ActionCandidate]) -> list[VoiceAction]:
        ordered = sorted(
            (candidate for candidate in candidates if candidate.action.action in self.allowed_actions),
            key=lambda candidate: (candidate.position, candidate.priority, candidate.action.action),
        )
        selected: list[VoiceAction] = []
        seen: set[tuple[Any, ...]] = set()
        absolute_volume_seen = False
        for candidate in ordered:
            action = candidate.action
            if action.action in {"volume_set", "volume_min", "volume_max"}:
                if absolute_volume_seen:
                    continue
                absolute_volume_seen = True
                key = (action.domain, "volume_absolute")
            elif action.action in {"volume_down", "volume_up"} and absolute_volume_seen:
                continue
            elif action.action == "switch_identity":
                key = (action.domain, action.action, action.target)
            elif action.action == "play_scene":
                key = (action.domain, action.action, action.scene, action.index)
            else:
                key = (action.domain, action.action)
            if key in seen:
                continue
            seen.add(key)
            selected.append(action)
            if len(selected) >= self.max_actions:
                break
        return selected

    def _volume_set_matches(self, compact: str) -> list[tuple[int, int, str]]:
        patterns = (
            re.compile(rf"(?:音量|声音)(?:调到|设置到|设到|到|调成|改成|变成)?(?:百分之)?(?P<num>{self._NUMBER_TEXT})"),
            re.compile(rf"(?:调到|设置到|设到|到|调成|改成|变成)(?:百分之)?(?P<num>{self._NUMBER_TEXT})(?:的)?(?:音量|声音)"),
        )
        matches: list[tuple[int, int, str]] = []
        for pattern in patterns:
            for match in pattern.finditer(compact):
                value = self._parse_number(match.group("num"))
                if value is None:
                    continue
                matches.append((match.start(), value, match.group(0)))
        return matches

    def _should_play_scene(self, compact: str, default_scene: str, scene: str, index: int | None) -> bool:
        if self._is_context_query(compact):
            return False
        if self._contains_any(compact, self._PLAY_PATTERNS):
            return True
        if self._contains_any(compact, self._SCENE_MEDIA_PATTERNS):
            return True
        return index is not None

    def _is_context_query(self, compact: str) -> bool:
        if not compact:
            return False
        if self._contains_any(compact, self._SCENE_MEDIA_PATTERNS):
            return False
        return self._contains_any(compact, self._MEMORY_QUERY_PATTERNS)

    def _infer_scene(self, compact: str, default_scene: str) -> str:
        if self._contains_any(compact, self._SLEEP_SCENE_KEYWORDS):
            return "sleep"
        if self._contains_any(compact, self._PLAY_SCENE_KEYWORDS):
            return "play"
        if self._contains_any(compact, self._LEARN_SCENE_KEYWORDS):
            return "learn"
        return default_scene

    def _mentions_scene(self, compact: str) -> bool:
        return self._contains_any(compact, self._SLEEP_SCENE_KEYWORDS + self._PLAY_SCENE_KEYWORDS + self._LEARN_SCENE_KEYWORDS)

    def _first_scene_position(self, compact: str) -> int:
        return self._first_position(compact, self._SLEEP_SCENE_KEYWORDS + self._PLAY_SCENE_KEYWORDS + self._LEARN_SCENE_KEYWORDS)

    def _is_story_command(self, compact: str) -> bool:
        if "故事" not in compact:
            return False
        if self._contains_any(compact, ("故事音乐", "播放故事音乐", "故事歌", "故事歌曲")):
            return False
        return self._contains_any(compact, ("讲", "说", "来个", "来一个", "编", "哄睡故事", "睡前故事"))

    def _parse_music_ordinal(self, compact: str) -> tuple[int, int] | None:
        explicit = re.search(rf"第\s*(?P<num>{self._NUMBER_TEXT})\s*(?P<unit>首歌|歌曲|首|手|曲|歌)", compact)
        if explicit:
            value = self._parse_number(explicit.group("num"))
            if value is not None:
                return max(0, value - 1), explicit.start()

        contextual = re.search(rf"第\s*(?P<num>{self._NUMBER_TEXT})\s*(?P<unit>个|段)", compact)
        if contextual and self._has_ordinal_select_context(compact, contextual.start(), contextual.end()):
            value = self._parse_number(contextual.group("num"))
            if value is not None:
                return max(0, value - 1), contextual.start()

        shorthand = re.search(rf"(?P<num>{self._NUMBER_TEXT})\s*(?P<unit>首歌|歌曲|首|手|曲|歌|个|段)", compact)
        if shorthand and self._has_ordinal_select_context(compact, shorthand.start(), shorthand.end()):
            value = self._parse_number(shorthand.group("num"))
            if value is not None and value > 1:
                return max(0, value - 1), shorthand.start()
        return None

    def _has_ordinal_select_context(self, compact: str, start: int, end: int) -> bool:
        prefix = compact[max(0, start - 5) : start]
        suffix = compact[end : min(len(compact), end + 4)]
        return self._contains_any(prefix, self._ORDINAL_SELECT_VERBS) or self._contains_any(suffix, self._ORDINAL_SELECT_VERBS)

    def _parse_number(self, text: str) -> int | None:
        if not text:
            return None
        if text.isdigit():
            return int(text)
        digits = {
            "零": 0,
            "〇": 0,
            "一": 1,
            "二": 2,
            "两": 2,
            "三": 3,
            "四": 4,
            "五": 5,
            "六": 6,
            "七": 7,
            "八": 8,
            "九": 9,
        }
        if text in digits:
            return digits[text]
        if text in {"百", "一百"}:
            return 100
        if "十" in text:
            head, _, tail = text.partition("十")
            tens = 1 if not head else digits.get(head)
            if tens is None:
                return None
            ones = 0 if not tail else digits.get(tail)
            if ones is None:
                return None
            return tens * 10 + ones
        return None

    def _contains_any(self, compact: str, patterns: Iterable[str]) -> bool:
        return any(pattern in compact for pattern in patterns)

    def _first_position(self, compact: str, patterns: Iterable[str]) -> int:
        positions = [compact.find(pattern) for pattern in patterns if compact.find(pattern) >= 0]
        return min(positions) if positions else -1
