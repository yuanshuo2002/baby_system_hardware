from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

import customtkinter as ctk

from core.vision_state_classifier import classify_baby_state
from ui.text_utils import GUI_FONT_FAMILY, normalize_gui_text


CATEGORY_COLORS = {
    "熟睡": ("熟睡", "#E3F2FD", "#1976D2"),
    "侧睡趴睡": ("侧睡/趴睡", "#FFF3E0", "#F57C00"),
    "刚睡醒": ("刚睡醒", "#E8F5E9", "#388E3C"),
    "坐起": ("坐起", "#F3E5F5", "#7B1FA2"),
    "翻身": ("翻身", "#ECEFF1", "#546E7A"),
    "站立": ("站立", "#FFEBEE", "#D32F2F"),
    "高兴玩耍": ("高兴玩耍", "#FFF9C4", "#FBC02D"),
    "哭闹": ("哭闹", "#FFEBEE", "#D32F2F"),
    "危险动作": ("危险动作", "#FFEBEE", "#D32F2F"),
}

CRITICAL_CATEGORIES = {"站立", "哭闹", "危险动作"}


@dataclass(frozen=True)
class VisionPanelStyles:
    module_background: str
    main_text: str
    secondary_text: str
    border_color: str


def format_vision_timestamp(timestamp: Any) -> str:
    text = str(timestamp or "")
    if not text:
        return "--:--:--"
    try:
        dt = datetime.strptime(text, "%a, %d %b %Y %H:%M:%S GMT")
        return dt.strftime("%H:%M:%S")
    except ValueError:
        return text[:8]


def resolve_vision_category(item: dict[str, Any]) -> str:
    category = str(item.get("category") or "")
    if category:
        return category
    return classify_baby_state(str(item.get("imgcontent") or "")) or ""


def vision_item_display_signature(item: dict[str, Any]) -> str:
    item_id = str(item.get("id") or "")
    timestamp = str(item.get("timestamp") or "")
    content = str(item.get("imgcontent") or "")
    category = resolve_vision_category(item)
    return "\u001f".join([item_id, timestamp, content, category])


class VisionItemSlot:
    def __init__(self, parent, styles: VisionPanelStyles):
        self.styles = styles
        self.signature = ""
        self.visible = False

        self.frame = ctk.CTkFrame(
            parent,
            height=98,
            fg_color=styles.module_background,
            corner_radius=8,
            border_width=1,
            border_color=styles.border_color,
        )
        self.frame.pack_propagate(False)

        self.time_label = ctk.CTkLabel(
            self.frame,
            text="--:--:--",
            font=(GUI_FONT_FAMILY, 10),
            text_color=styles.secondary_text,
            height=16,
        )
        self.time_label.pack(anchor="w", padx=10, pady=(7, 1))

        self.content_label = ctk.CTkLabel(
            self.frame,
            text="",
            font=(GUI_FONT_FAMILY, 11, "bold"),
            text_color=styles.main_text,
            wraplength=300,
            justify="left",
            height=42,
        )
        self.content_label.pack(anchor="w", padx=10, pady=(0, 3))

        self.category_label = ctk.CTkLabel(
            self.frame,
            text="",
            font=(GUI_FONT_FAMILY, 9, "bold"),
            text_color=styles.secondary_text,
            fg_color="transparent",
            corner_radius=4,
            height=18,
        )
        self.category_label.pack(anchor="w", padx=10, pady=(0, 5))

    def show(self, item: dict[str, Any]):
        if not self.visible:
            self.frame.pack(fill="x", padx=5, pady=5)
            self.visible = True

        signature = vision_item_display_signature(item)
        if signature == self.signature:
            return

        self.signature = signature
        content = normalize_gui_text(item.get("imgcontent") or "无描述")
        category = resolve_vision_category(item)

        self.time_label.configure(text=format_vision_timestamp(item.get("timestamp")))
        self.content_label.configure(text=content)

        if category in CATEGORY_COLORS:
            category_text, category_bg, category_fg = CATEGORY_COLORS[category]
            self.category_label.configure(
                text=normalize_gui_text(category_text),
                fg_color=category_bg,
                text_color=category_fg,
            )
        else:
            self.category_label.configure(
                text="",
                fg_color="transparent",
                text_color=self.styles.secondary_text,
            )

        if category in CRITICAL_CATEGORIES:
            self.frame.configure(border_color="#D32F2F", border_width=2)
        else:
            self.frame.configure(border_color=self.styles.border_color, border_width=1)

    def hide(self):
        if self.visible:
            self.frame.pack_forget()
            self.visible = False
        self.signature = ""


class VisionPanelUpdater:
    """Update the vision panel without rebuilding widgets on every refresh."""

    def __init__(self, parent, styles: VisionPanelStyles, max_items: int = 10):
        self.parent = parent
        self.styles = styles
        self.max_items = max(1, int(max_items))
        self.slots: list[VisionItemSlot] = [
            VisionItemSlot(parent, styles) for _ in range(self.max_items)
        ]
        self.current_signature: str | None = None
        self.empty_visible = False
        self.empty_label = ctk.CTkLabel(
            parent,
            text="暂无视觉数据",
            font=(GUI_FONT_FAMILY, 12),
            text_color=styles.secondary_text,
        )

    def update(self, vision_items: list[dict[str, Any]] | None):
        items = list(vision_items or [])[: self.max_items]
        signature = "|".join(vision_item_display_signature(item) for item in items)
        if signature == self.current_signature:
            return
        self.current_signature = signature

        if not items:
            self._show_empty()
            self._hide_slots_from(0)
            return

        self._hide_empty()
        for index, item in enumerate(items):
            self.slots[index].show(item)
        self._hide_slots_from(len(items))

    def _show_empty(self):
        if not self.empty_visible:
            self.empty_label.pack(pady=20)
            self.empty_visible = True

    def _hide_empty(self):
        if self.empty_visible:
            self.empty_label.pack_forget()
            self.empty_visible = False

    def _hide_slots_from(self, start_index: int):
        for slot in self.slots[start_index:]:
            slot.hide()
