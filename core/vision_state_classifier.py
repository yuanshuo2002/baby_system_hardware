# -*- coding: utf-8 -*-
"""Robust text rules for baby visual state classification."""

from __future__ import annotations


CATEGORY_KEYWORDS = {
    "熟睡": ["熟睡", "深睡", "睡得香", "安静睡觉", "睡得很沉", "睡着", "睡觉", "入睡", "继续睡", "闭眼"],
    "侧睡趴睡": ["侧睡", "趴睡", "侧卧", "俯卧", "侧身睡", "趴着睡"],
    "刚睡醒": ["刚睡醒", "醒来", "睡醒", "揉眼睛", "打哈欠", "伸懒腰"],
    "坐起": ["坐起", "坐着", "坐起来", "坐立", "端坐"],
    "翻身": ["翻身", "翻转", "滚动", "翻来覆去"],
    "站立": ["站立", "站着", "站起来", "直立", "站起", "爬高", "攀爬", "边缘"],
    "高兴玩耍": ["高兴", "开心", "玩耍", "玩乐", "游戏", "互动", "逗玩", "挥手", "拍手", "持续笑", "大笑"],
    "哭闹": ["哭闹", "哭", "大哭", "哭喊", "流泪", "哭泣", "难受", "痛苦", "不舒服", "难过", "疼痛", "受伤"],
    "危险动作": ["危险", "摔倒", "跌落", "坠落", "碰撞", "撞", "磕", "碰", "跌倒", "翻倒", "窒息", "卡住", "被困", "挣扎", "独自", "无人看管", "离开", "消失"],
}

NEGATIVE_PREFIXES = ("未", "没", "没有", "无", "并未", "并没有", "不是")
TRANSIENT_WORDS = ("一下", "短暂", "偶尔", "轻微", "稍微", "瞬间", "片刻", "一会儿")
SLEEP_CONTEXT_WORDS = ("睡", "熟睡", "睡着", "睡觉", "入睡", "闭眼", "躺着", "卧着", "继续睡")
WAKE_STABLE_WORDS = ("睁眼", "醒着", "清醒", "持续醒", "坐起", "站起", "玩耍", "互动")
WAKE_EVENT_WORDS = ("刚睡醒", "睡醒", "醒来", "醒了", "睁眼", "清醒")
PLAY_STABLE_WORDS = ("玩耍", "玩乐", "游戏", "互动", "逗玩", "挥手", "拍手", "抓玩具", "看玩具", "持续笑", "大笑")
SMILE_WORDS = ("笑", "微笑", "露出笑容")
BABY_CONTEXT_WORDS = ("宝宝", "婴儿", "幼儿", "小宝宝", "小婴儿", "小孩", "孩子", "儿童", "婴儿床", "宝宝床", "摇篮", "奶瓶", "尿不湿", "纸尿裤")
NON_BABY_SCENE_WORDS = (
    "成人",
    "大人",
    "成年人",
    "男子",
    "男士",
    "男人",
    "女子",
    "女士",
    "女人",
    "老人",
    "家长",
    "父母",
    "妈妈",
    "爸爸",
    "用户",
    "一个人",
    "有人",
    "人物",
    "人员",
    "测试者",
    "镜头前的人",
    "摄像头前的人",
    "坐着的人",
    "站着的人",
    "测试人员",
    "工作人员",
)
NO_BABY_WORDS = (
    "没有宝宝",
    "未见宝宝",
    "未检测到宝宝",
    "没有婴儿",
    "未见婴儿",
    "不是宝宝",
    "不是婴儿",
    "没有小孩",
    "未见小孩",
)
UPRIGHT_AWAKE_WORDS = ("坐着", "坐起", "坐起来", "端坐", "站着", "站立", "站起来", "直立", "清醒", "醒着", "睁眼")
BED_SLEEP_WORDS = ("躺着", "卧着", "平躺", "仰卧", "侧卧", "侧躺", "趴着", "床上", "婴儿床", "摇篮", "睡着", "睡觉", "熟睡", "入睡")
BABY_ACTION_SUBJECTS = ("宝宝", "婴儿", "幼儿", "小宝宝", "小婴儿", "小孩", "孩子", "儿童")
NON_BABY_ACTION_SUBJECTS = NON_BABY_SCENE_WORDS + ("陌生人", "未知人员", "陌生人员", "陌生面孔")
ACTION_CATEGORY_WORDS = {
    "坐起": ("坐着", "坐起", "坐起来", "坐立", "端坐"),
    "站立": ("站立", "站着", "站起来", "直立", "站起", "爬高", "攀爬"),
    "翻身": ("翻身", "翻转", "滚动", "翻来覆去"),
}
WEAK_CRY_WORDS = ("哭", "哭了一下", "哼唧", "抽泣")
STRONG_CRY_WORDS = ("哭闹", "大哭", "哭喊", "持续哭", "一直哭", "哭泣", "流泪")
MINOR_MOTION_WORDS = (
    "动了一下",
    "翻了一下",
    "翻动一下",
    "翻身后继续睡",
    "翻了个身继续睡",
    "抬手一下",
    "踢腿一下",
    "伸懒腰",
)


def compact_text(text: str) -> str:
    return str(text or "").lower().replace(" ", "").replace("\n", "")


def contains_any(text: str, words: tuple[str, ...] | list[str]) -> bool:
    return any(word in text for word in words)


def contains_positive_keyword(text: str, keyword: str) -> bool:
    idx = text.find(keyword)
    while idx != -1:
        prefix = text[max(0, idx - 4):idx]
        if not any(prefix.endswith(neg) for neg in NEGATIVE_PREFIXES):
            return True
        idx = text.find(keyword, idx + len(keyword))
    return False


def is_transient_smile_during_sleep(text: str) -> bool:
    has_sleep = contains_any(text, SLEEP_CONTEXT_WORDS)
    has_smile = contains_any(text, SMILE_WORDS)
    has_transient = contains_any(text, TRANSIENT_WORDS)
    has_stable_play = contains_any(text, PLAY_STABLE_WORDS)
    has_wake_stable = contains_any(text, WAKE_STABLE_WORDS)
    return has_sleep and has_smile and (has_transient or "继续睡" in text) and not has_stable_play and not has_wake_stable


def is_transient_non_state_during_sleep(text: str) -> bool:
    has_sleep = contains_any(text, SLEEP_CONTEXT_WORDS)
    if not has_sleep:
        return False
    if contains_any(text, PLAY_STABLE_WORDS) or contains_any(text, STRONG_CRY_WORDS):
        return False
    transient_signal = (
        is_transient_smile_during_sleep(text)
        or (contains_any(text, WEAK_CRY_WORDS) and contains_any(text, TRANSIENT_WORDS))
        or contains_any(text, MINOR_MOTION_WORDS)
        or (contains_any(text, WAKE_EVENT_WORDS) and ("继续睡" in text or "又闭眼" in text))
    )
    return transient_signal and ("继续睡" in text or contains_any(text, TRANSIENT_WORDS) or "又闭眼" in text)


def category_has_positive_keyword(text: str, category: str) -> bool:
    return any(contains_positive_keyword(text, keyword) for keyword in CATEGORY_KEYWORDS.get(category, []))


def has_baby_context(text: str) -> bool:
    return contains_any(text, BABY_CONTEXT_WORDS)


def is_explicit_non_baby_scene(text: str) -> bool:
    if contains_any(text, NO_BABY_WORDS):
        return True
    if has_baby_context(text):
        return False
    return contains_any(text, NON_BABY_SCENE_WORDS)


def has_sleep_posture_context(text: str) -> bool:
    return contains_any(text, BED_SLEEP_WORDS)


def subject_has_action(text: str, subjects: tuple[str, ...], action_words: tuple[str, ...]) -> bool:
    for subject in subjects:
        for action in action_words:
            if (
                f"{subject}{action}" in text
                or f"{subject}正在{action}" in text
                or f"{subject}处于{action}" in text
            ):
                return True
    return False


def action_is_likely_non_baby(text: str, category: str) -> bool:
    action_words = ACTION_CATEGORY_WORDS.get(category, ())
    if not action_words:
        return False
    return (
        subject_has_action(text, NON_BABY_ACTION_SUBJECTS, action_words)
        and not subject_has_action(text, BABY_ACTION_SUBJECTS, action_words)
    )


def classify_baby_state(text: str) -> str | None:
    """Classify backend visual text into a stable baby state.

    The rules intentionally avoid letting short expressions, such as a smile
    while sleeping, override a stronger sleep posture.
    """

    compact = compact_text(text)
    if not compact:
        return None

    if is_explicit_non_baby_scene(compact):
        return None

    if category_has_positive_keyword(compact, "危险动作"):
        return "危险动作"

    if category_has_positive_keyword(compact, "侧睡趴睡"):
        if not has_baby_context(compact) and contains_any(compact, NON_BABY_SCENE_WORDS):
            return None
        return "侧睡趴睡"

    if is_transient_non_state_during_sleep(compact):
        return "熟睡"

    if contains_any(compact, STRONG_CRY_WORDS) or category_has_positive_keyword(compact, "哭闹"):
        return "哭闹"

    for category in ("站立", "坐起", "翻身"):
        if category_has_positive_keyword(compact, category):
            if not has_baby_context(compact) and contains_any(compact, NON_BABY_SCENE_WORDS):
                return None
            if action_is_likely_non_baby(compact, category):
                continue
            return category

    if category_has_positive_keyword(compact, "刚睡醒"):
        if "继续睡" not in compact and "又闭眼" not in compact:
            if not has_baby_context(compact) and contains_any(compact, NON_BABY_SCENE_WORDS):
                return None
            return "刚睡醒"

    if contains_any(compact, SLEEP_CONTEXT_WORDS) and not contains_any(compact, WAKE_EVENT_WORDS + WAKE_STABLE_WORDS):
        has_sleep_evidence = has_sleep_posture_context(compact)
        if has_baby_context(compact) and has_sleep_evidence and not contains_positive_keyword(compact, "哭"):
            return "熟睡"
        return None

    if contains_any(compact, SMILE_WORDS) and not contains_any(compact, PLAY_STABLE_WORDS):
        if contains_any(compact, TRANSIENT_WORDS):
            return None

    if category_has_positive_keyword(compact, "高兴玩耍"):
        if contains_any(compact, PLAY_STABLE_WORDS):
            return "高兴玩耍"
        return None

    if category_has_positive_keyword(compact, "熟睡"):
        if contains_any(compact, UPRIGHT_AWAKE_WORDS):
            return None
        if not has_baby_context(compact):
            return None
        return "熟睡"

    if contains_any(compact, WEAK_CRY_WORDS):
        return "哭闹"

    return None
