from __future__ import annotations

import re


GUI_FONT_FAMILY = "WenQuanYi Zen Hei"

_DISPLAY_REPLACEMENTS = {
    "✅": "[成功]",
    "❌": "[错误]",
    "⚠️": "[警告]",
    "⚠": "[警告]",
    "▶": "[开始]",
    "⏸": "[暂停]",
    "⏮": "[上一首]",
    "⏭": "[下一首]",
    "💤": "[睡眠]",
    "👂": "[聆听]",
    "🧠": "[思考]",
    "🔊": "[回复]",
    "🛡️": "[监控]",
    "🛡": "[监控]",
    "🎧": "[点播]",
    "🎵": "[音乐]",
    "🎤": "[语音]",
    "🎙️": "[语音]",
    "🎙": "[语音]",
    "📡": "[雷达]",
    "📶": "[信号]",
    "👁️": "[视觉]",
    "👁": "[视觉]",
    "🎮": "[模拟]",
    "❤️": "[心率]",
    "❤": "[心率]",
    "💨": "[呼吸]",
    "📏": "[距离]",
    "🏃": "[运动]",
    "👤": "[存在]",
    "👩\u200d🍼": "[保姆]",
    "👩": "[母亲]",
    "👨": "[父亲]",
}

_NON_BMP_RE = re.compile(r"[\U00010000-\U0010ffff]")


def normalize_gui_text(value) -> str:
    """Return GUI-safe text for Linux fonts that may not support emoji."""

    text = str(value or "")
    for old, new in _DISPLAY_REPLACEMENTS.items():
        text = text.replace(old, new)
    text = text.replace("\ufe0f", "").replace("\u200d", "")
    text = text.replace("�", "")
    return _NON_BMP_RE.sub("", text)
