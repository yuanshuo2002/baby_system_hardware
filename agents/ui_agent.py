import customtkinter as ctk
import cv2
import threading
import time
import sys
from PIL import Image
from datetime import datetime
import json
import re
import subprocess
from pathlib import Path

from config.settings import SOOTHING_COMMANDS_CHANNEL, LANGGRAPH_INPUT_CHANNEL
from config.baby_state_config import BabyStateConfig
from contracts import BabyStateEvent, SoothingCommand
from services.vision.camera_device import CameraOpenConfig
from services.vision.camera_stream import LatestFrameVideoStream
from ui.text_utils import GUI_FONT_FAMILY, normalize_gui_text
from ui.vision_panel import VisionPanelStyles, VisionPanelUpdater

ctk.set_appearance_mode("Light")
ctk.set_default_color_theme("blue")

PRIMARY_COLOR = "#F8C8DC"
SECONDARY_COLOR = "#C1E7E3"
ACCENT_COLOR = "#FFF3BF"
MAIN_BACKGROUND = "#FFF9F0"
MODULE_BACKGROUND = "#FFFFFF"
MAIN_TEXT = "#5A5A5A"
SECONDARY_TEXT = "#948A75"
BORDER_COLOR = "#D9E9E7"
SUCCESS_COLOR = "#8BC34A"
WARNING_COLOR = "#FF9800"
# 音乐播放器按钮：深底 + 白字，避免与 MAIN_BACKGROUND / 浅粉浅青混淆
PLAYER_BTN_SIDE_FG = "#3D6B7A"
PLAYER_BTN_SIDE_HOVER = "#325A66"
PLAYER_BTN_CENTER_FG = "#B84D6B"
PLAYER_BTN_CENTER_HOVER = "#A03F5A"
PLAYER_BTN_TEXT = "#FFFFFF"
PLAYER_ROW_LABEL_TEXT = "#3D4F5C"
ERROR_COLOR = "#F44336"
DEFAULT_VIDEO_PREVIEW_MAX_WIDTH = 640
DEFAULT_VIDEO_PREVIEW_MAX_HEIGHT = 480
MIN_VIDEO_PREVIEW_WIDTH = 320
MIN_VIDEO_PREVIEW_HEIGHT = 240
MAX_VIDEO_PREVIEW_WIDTH = 960
MAX_VIDEO_PREVIEW_HEIGHT = 720


class SmartCribApp(ctk.CTk):
    def __init__(self):
        super().__init__()

        self.title("智能婴儿监护助手 - Smart Baby Monitor")
        self.geometry("1280x768")
        self.configure(fg_color=MAIN_BACKGROUND)
        self.resizable(True, True)

        self.is_monitoring = False
        self.video_stream = None
        self.voice_assistant = None
        self.start_time = None
        self.redis_client = None
        self.current_identity = "nanny"
        self._music_manager_process = None
        self._music_voice_tip_window = None
        self._music_voice_tip_windows = []
        self._music_voice_tip_close_job = None
        self._music_voice_tip_textbox = None
        self._voice_profile_window = None
        self._voice_profile_status_label = None
        self._voice_profile_mapping_label = None
        self._voice_profile_role_combo = None
        self._voice_profile_role_name_to_id = {}
        self._voice_profile_identity_names = {}
        self._voice_profile_voice_scroll = None
        self._voice_profile_voice_var = None
        self._voice_profile_voice_buttons = []
        self._voice_profile_available_ids = set()
        self._voice_profile_original_mappings = {}
        self._voice_profile_loading = False
        self._video_thread = None
        self._video_stream_lock = threading.Lock()
        self._video_capture_opening = False
        self._video_camera_config = CameraOpenConfig()
        self._video_capture_width = 640
        self._video_capture_height = 480
        self._video_display_max_width = DEFAULT_VIDEO_PREVIEW_MAX_WIDTH
        self._video_display_max_height = DEFAULT_VIDEO_PREVIEW_MAX_HEIGHT
        self._video_target_fps = 10
        self._video_last_perf_log = 0.0
        self._video_slow_frames = 0
        self._video_frames_seen = 0
        self._video_stopping = False
        self._video_update_pending = False
        self._video_update_lock = threading.Lock()
        self._vision_ui_lock = threading.Lock()
        self._vision_panel = None
        self._pending_vision_items = None
        self._vision_update_after_id = None
        self._runtime_log_lock = threading.Lock()
        self._last_window_size = None
        self._window_configure_after_id = None
        self.runtime_log_path = self._create_runtime_log_file()

        self.bind("<Configure>", self.on_window_configure)
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.last_configure_time = 0
        self.is_configuring = False

        self.layout_design()
        if self.runtime_log_path:
            self.log_msg(f"[日志] 本次运行日志文件: {self.runtime_log_path}")

        # 初始化 BabyAgentSystem
        self._initialize_system()

    def apply_video_config(self, vision_config):
        """从 config.json 应用摄像头预览参数；限制范围避免边缘设备被过高帧率拖垮。"""
        cfg = vision_config or {}
        try:
            self._video_camera_config = CameraOpenConfig.from_vision_config(cfg)
            self._video_capture_width = self._video_camera_config.width
            self._video_capture_height = self._video_camera_config.height
            self._video_target_fps = self._video_camera_config.fps
            self._video_display_max_width = self._bounded_int(
                cfg.get("preview_display_max_width", DEFAULT_VIDEO_PREVIEW_MAX_WIDTH),
                MIN_VIDEO_PREVIEW_WIDTH,
                MAX_VIDEO_PREVIEW_WIDTH,
                DEFAULT_VIDEO_PREVIEW_MAX_WIDTH,
            )
            self._video_display_max_height = self._bounded_int(
                cfg.get("preview_display_max_height", DEFAULT_VIDEO_PREVIEW_MAX_HEIGHT),
                MIN_VIDEO_PREVIEW_HEIGHT,
                MAX_VIDEO_PREVIEW_HEIGHT,
                DEFAULT_VIDEO_PREVIEW_MAX_HEIGHT,
            )
            self._apply_video_label_size()
        except Exception as e:
            self.log_msg(f"[摄像头] 读取视频配置失败，使用默认参数: {e}")

    @staticmethod
    def _bounded_int(value, minimum: int, maximum: int, default: int) -> int:
        try:
            parsed = int(value)
        except (TypeError, ValueError):
            return default
        return max(minimum, min(maximum, parsed))

    def _apply_video_label_size(self):
        label = getattr(self, "video_label", None)
        if label is None:
            return
        try:
            label.configure(
                width=self._video_display_max_width,
                height=self._video_display_max_height,
            )
        except Exception:
            pass

    def _create_runtime_log_file(self):
        try:
            project_root = Path(__file__).resolve().parents[1]
            log_dir = project_root / "logs"
            log_dir.mkdir(parents=True, exist_ok=True)
            started_at = datetime.now()
            log_path = log_dir / f"ui_runtime_{started_at.strftime('%Y%m%d_%H%M%S')}.md"
            header = (
                "# Smart Baby Monitor UI Runtime Log\n\n"
                f"- Started: `{started_at.strftime('%Y-%m-%d %H:%M:%S')}`\n"
                f"- Working directory: `{project_root}`\n"
                f"- Python: `{sys.executable}`\n\n"
                "| Time | Message |\n"
                "|---|---|\n"
            )
            log_path.write_text(header, encoding="utf-8")
            return log_path
        except Exception as e:
            try:
                print(f"初始化运行日志文件失败: {e}")
            except Exception:
                pass
            return None

    def _append_runtime_log(self, timestamp: str, msg):
        log_path = getattr(self, "runtime_log_path", None)
        if not log_path:
            return
        try:
            message = str(msg).replace("\r\n", "\n").replace("\r", "\n")
            message = message.replace("|", "\\|").replace("\n", "<br>")
            timestamp = str(timestamp).replace("|", "\\|")
            with self._runtime_log_lock:
                with Path(log_path).open("a", encoding="utf-8") as f:
                    f.write(f"| {timestamp} | {message} |\n")
        except Exception as e:
            try:
                print(f"写入运行日志失败: {e}")
            except Exception:
                pass

    def layout_design(self):
        self.scroll_frame = ctk.CTkScrollableFrame(
            self,
            fg_color=MAIN_BACKGROUND,
            label_text="",
            scrollbar_button_color=PRIMARY_COLOR,
            scrollbar_button_hover_color="#F0B8CD",
        )
        self.scroll_frame.pack(fill="both", expand=True)

        self.header_frame = ctk.CTkFrame(self.scroll_frame, height=80, fg_color="transparent")
        self.header_frame.pack(fill="x", padx=24, pady=15)
        self.header_frame.grid_columnconfigure(0, weight=1)
        self.header_frame.grid_columnconfigure(1, weight=1)

        self.title_label = ctk.CTkLabel(
            self.header_frame,
            text="智能婴儿监护助手",
            font=(GUI_FONT_FAMILY, 24, "bold"),
            text_color=MAIN_TEXT,
        )
        self.title_label.grid(row=0, column=0, sticky="w", padx=0)

        self.status_info_label = ctk.CTkLabel(
            self.header_frame,
            text="系统就绪",
            font=(GUI_FONT_FAMILY, 12, "bold"),
            text_color=SECONDARY_TEXT,
        )
        self.status_info_label.grid(row=1, column=0, sticky="w", padx=0, pady=(5, 10))

        header_actions = ctk.CTkFrame(self.header_frame, fg_color="transparent")
        header_actions.grid(row=0, column=1, sticky="e", padx=0, rowspan=2)

        self.music_manager_btn = ctk.CTkButton(
            header_actions,
            text="音乐管理",
            command=self.open_music_manager,
            font=(GUI_FONT_FAMILY, 13, "bold"),
            fg_color=SECONDARY_COLOR,
            hover_color="#A9DCD7",
            text_color="#5A5A5A",
            width=130,
            height=45,
            corner_radius=12,
        )
        self.music_manager_btn.pack(side="left", padx=(0, 10))

        self.music_voice_tip_btn = ctk.CTkButton(
            header_actions,
            text="?",
            command=self.toggle_music_voice_tips,
            font=(GUI_FONT_FAMILY, 14, "bold"),
            fg_color="#FFFFFF",
            hover_color="#FFF3BF",
            text_color=MAIN_TEXT,
            border_width=1,
            border_color=BORDER_COLOR,
            width=32,
            height=32,
            corner_radius=16,
        )
        self.music_voice_tip_btn.pack(side="left", padx=(0, 10))

        self.monitor_btn = ctk.CTkButton(
            header_actions,
            text="开始监控",
            command=self.toggle_monitoring,
            font=(GUI_FONT_FAMILY, 14, "bold"),
            fg_color=PRIMARY_COLOR,
            hover_color="#F0B8CD",
            text_color="#5A5A5A",
            width=180,
            height=45,
            corner_radius=12,
        )
        self.monitor_btn.pack(side="left")

        self.main_container = ctk.CTkFrame(self.scroll_frame, fg_color="transparent")
        self.main_container.pack(fill="both", expand=True, padx=24, pady=15)
        self.main_container.grid_columnconfigure(0, weight=7)
        self.main_container.grid_columnconfigure(1, weight=5)

        self.left_panel = ctk.CTkFrame(self.main_container, fg_color="transparent")
        self.left_panel.grid(row=0, column=0, sticky="nsew", padx=(0, 20))
        self.left_panel.grid_rowconfigure(0, weight=3)
        self.left_panel.grid_rowconfigure(1, weight=1)

        self.video_frame = ctk.CTkFrame(
            self.left_panel,
            fg_color=MODULE_BACKGROUND,
            corner_radius=12,
            border_width=1,
            border_color=BORDER_COLOR,
        )
        self.video_frame.grid(row=0, column=0, sticky="nsew", pady=(0, 20))
        self.video_frame.grid_rowconfigure(0, weight=1)
        self.video_frame.grid_columnconfigure(0, weight=1)

        self.video_label = ctk.CTkLabel(
            self.video_frame,
            text="需要摄像头权限点击右上角 '开始监控'",
            font=(GUI_FONT_FAMILY, 14),
            text_color=SECONDARY_TEXT,
            width=self._video_display_max_width,
            height=self._video_display_max_height,
        )
        self.video_label.pack(anchor="center", padx=10, pady=10)

        self.radar_frame = ctk.CTkFrame(
            self.left_panel,
            fg_color=SECONDARY_COLOR,
            corner_radius=12,
            border_width=1,
            border_color=BORDER_COLOR,
        )
        self.radar_frame.grid(row=1, column=0, sticky="nsew")

        self.radar_title = ctk.CTkLabel(
            self.radar_frame,
            text="毫米波雷达 (实时数据)",
            font=(GUI_FONT_FAMILY, 14, "bold"),
            text_color=MAIN_TEXT,
        )
        self.radar_title.pack(anchor="w", padx=20, pady=10)

        # 雷达数据显示区域
        self.radar_data_frame = ctk.CTkFrame(
            self.radar_frame,
            fg_color=MODULE_BACKGROUND,
            corner_radius=8,
            border_width=1,
            border_color=BORDER_COLOR,
        )
        self.radar_data_frame.pack(fill="both", expand=True, padx=15, pady=(5, 10))

        # 数据标签
        self.radar_data_labels = {}
        data_items = [
            ("heart_rate", "心率", "--"),
            ("breath_rate", "呼吸率", "--"),
            ("distance", "距离", "-- cm"),
            ("movement", "运动状态", "静止"),
            ("presence", "存在状态", "无人")
        ]

        for i, (key, label, default) in enumerate(data_items):
            item_frame = ctk.CTkFrame(self.radar_data_frame, fg_color="transparent")
            item_frame.pack(fill="x", padx=10, pady=5)
            item_frame.grid_columnconfigure(0, weight=1)
            item_frame.grid_columnconfigure(1, weight=2)

            ctk.CTkLabel(
                item_frame,
                text=label,
                font=(GUI_FONT_FAMILY, 11, "bold"),
                text_color=MAIN_TEXT
            ).grid(row=0, column=0, sticky="w")

            value_label = ctk.CTkLabel(
                item_frame,
                text=default,
                font=(GUI_FONT_FAMILY, 12, "bold"),
                text_color=MAIN_TEXT
            )
            value_label.grid(row=0, column=1, sticky="e")
            self.radar_data_labels[key] = value_label

        # 状态指示
        self.radar_status_label = ctk.CTkLabel(
            self.radar_data_frame,
            text="数据加载中...",
            font=(GUI_FONT_FAMILY, 10),
            text_color=SECONDARY_TEXT
        )
        self.radar_status_label.pack(anchor="center", pady=(10, 5))

        self._setup_voice_identity_block()

        # 新增: 婴儿状态模拟按钮区域
        self._setup_baby_state_simulation_block()

    def _setup_voice_identity_block(self):
        self.voice_identity_frame = ctk.CTkFrame(
            self.radar_frame,
            fg_color=MODULE_BACKGROUND,
            corner_radius=8,
            border_width=1,
            border_color=BORDER_COLOR,
        )
        self.voice_identity_frame.pack(side="bottom", padx=15, pady=(5, 10), fill="x")

        identity_header = ctk.CTkLabel(
            self.voice_identity_frame,
            text="语音身份",
            font=(GUI_FONT_FAMILY, 11, "bold"),
            text_color=MAIN_TEXT,
        )
        identity_header.pack(anchor="w", padx=10, pady=(8, 5))

        self.identity_buttons = {}
        self.current_identity = "nanny"

        identities = [
            ("智能保姆", "nanny"),
            ("母亲", "mother"),
            ("父亲", "father"),
        ]

        btn_container = ctk.CTkFrame(self.voice_identity_frame, fg_color="transparent")
        btn_container.pack(fill="x", padx=10, pady=(0, 8))

        for i, (btn_text, identity_id) in enumerate(identities):
            btn = ctk.CTkButton(
                btn_container,
                text=btn_text,
                command=lambda id=identity_id: self._switch_identity(id),
                font=(GUI_FONT_FAMILY, 10, "bold"),
                fg_color=PRIMARY_COLOR if identity_id == "nanny" else "transparent",
                border_width=1,
                border_color=BORDER_COLOR,
                hover_color="#F0B8CD",
                text_color=MAIN_TEXT if identity_id == "nanny" else SECONDARY_TEXT,
                corner_radius=6,
                width=70,
                height=28,
            )
            btn.pack(side="left", padx=2)
            self.identity_buttons[identity_id] = btn

        self.voice_profile_btn = ctk.CTkButton(
            btn_container,
            text="音色设置",
            command=self.show_voice_profile_settings,
            font=(GUI_FONT_FAMILY, 10, "bold"),
            fg_color=SECONDARY_COLOR,
            hover_color="#A9DCD7",
            text_color=MAIN_TEXT,
            corner_radius=6,
            width=82,
            height=28,
        )
        self.voice_profile_btn.pack(side="right", padx=(8, 2))

        music_ctl = ctk.CTkFrame(self.voice_identity_frame, fg_color="transparent")
        music_ctl.pack(fill="x", padx=10, pady=(2, 8))

        self.music_voice_btn = ctk.CTkButton(
            music_ctl,
            text="音乐语音",
            command=self.toggle_music_voice_control,
            font=(GUI_FONT_FAMILY, 10, "bold"),
            fg_color=ACCENT_COLOR,
            hover_color="#FFEB85",
            text_color=MAIN_TEXT,
            width=120,
            height=30,
            corner_radius=8,
        )
        self.music_voice_btn.pack(side="left", padx=(0, 10))

        music_player_row = ctk.CTkFrame(
            self.voice_identity_frame,
            fg_color=MODULE_BACKGROUND,
            corner_radius=8,
            border_width=1,
            border_color=BORDER_COLOR,
        )
        music_player_row.pack(fill="x", padx=10, pady=(0, 8))
        ctk.CTkLabel(
            music_player_row,
            text="播放器（顺序：learn → play → sleep，与语音「上一首/下一首」一致）",
            font=(GUI_FONT_FAMILY, 9),
            text_color=PLAYER_ROW_LABEL_TEXT,
        ).pack(side="left", padx=(8, 8), pady=6)
        ctk.CTkButton(
            music_player_row,
            text="上一首",
            width=86,
            height=28,
            font=(GUI_FONT_FAMILY, 10, "bold"),
            fg_color=PLAYER_BTN_SIDE_FG,
            hover_color=PLAYER_BTN_SIDE_HOVER,
            text_color=PLAYER_BTN_TEXT,
            command=self._ui_player_previous,
        ).pack(side="left", padx=2, pady=6)
        ctk.CTkButton(
            music_player_row,
            text="⏯ 暂停/播放",
            width=102,
            height=28,
            font=(GUI_FONT_FAMILY, 10, "bold"),
            fg_color=PLAYER_BTN_CENTER_FG,
            hover_color=PLAYER_BTN_CENTER_HOVER,
            text_color=PLAYER_BTN_TEXT,
            command=self._ui_player_pause_resume,
        ).pack(side="left", padx=2, pady=6)
        ctk.CTkButton(
            music_player_row,
            text="下一首",
            width=86,
            height=28,
            font=(GUI_FONT_FAMILY, 10, "bold"),
            fg_color=PLAYER_BTN_SIDE_FG,
            hover_color=PLAYER_BTN_SIDE_HOVER,
            text_color=PLAYER_BTN_TEXT,
            command=self._ui_player_next,
        ).pack(side="left", padx=2, pady=6)

    def _ui_ensure_baby_system(self):
        if not hasattr(self, "_system") or self._system is None:
            self._system = self._create_baby_system()
            self._system_initialized = True
        self._system.start()

    def _create_baby_system(self):
        from app.container import build_container
        from app.lifecycle import BabyAgentSystem

        return BabyAgentSystem(build_container(self))

    def _ui_player_previous(self):
        try:
            self._ui_ensure_baby_system()
            self._system.ui_music_previous()
        except Exception as e:
            self.log_msg(f"[播放器] 上一首失败: {e}")

    def _ui_player_pause_resume(self):
        try:
            self._ui_ensure_baby_system()
            self._system.ui_music_pause_resume()
        except Exception as e:
            self.log_msg(f"[播放器] 暂停/播放失败: {e}")

    def _ui_player_next(self):
        try:
            self._ui_ensure_baby_system()
            self._system.ui_music_next()
        except Exception as e:
            self.log_msg(f"[播放器] 下一首失败: {e}")

    def show_voice_profile_settings(self):
        window = self._voice_profile_window
        if window is not None:
            try:
                if window.winfo_exists():
                    window.lift()
                    return
            except Exception:
                pass

        window = ctk.CTkToplevel(self)
        window.title("角色音色设置")
        window.geometry("760x570")
        window.minsize(680, 500)
        window.configure(fg_color=MAIN_BACKGROUND)
        window.transient(self)
        window.protocol("WM_DELETE_WINDOW", self.hide_voice_profile_settings)
        self._voice_profile_window = window

        content = ctk.CTkFrame(
            window,
            fg_color=MODULE_BACKGROUND,
            corner_radius=8,
            border_width=1,
            border_color=BORDER_COLOR,
        )
        content.pack(fill="both", expand=True, padx=14, pady=14)

        ctk.CTkLabel(
            content,
            text="角色音色设置",
            font=(GUI_FONT_FAMILY, 16, "bold"),
            text_color=MAIN_TEXT,
        ).pack(anchor="w", padx=18, pady=(16, 4))
        ctk.CTkLabel(
            content,
            text="先选择应用角色，再从远端音色库选择音色；保存后立即生效。",
            font=(GUI_FONT_FAMILY, 11),
            text_color=SECONDARY_TEXT,
        ).pack(anchor="w", padx=18, pady=(0, 12))

        role_row = ctk.CTkFrame(content, fg_color="transparent")
        role_row.pack(fill="x", padx=18, pady=(0, 10))
        ctk.CTkLabel(
            role_row,
            text="应用角色",
            width=90,
            anchor="w",
            font=(GUI_FONT_FAMILY, 12, "bold"),
            text_color=MAIN_TEXT,
        ).pack(side="left")
        self._voice_profile_identity_names = {
            "nanny": "智能保姆",
            "mother": "母亲",
            "father": "父亲",
        }
        self._voice_profile_role_name_to_id = {
            name: identity_id
            for identity_id, name in self._voice_profile_identity_names.items()
        }
        role_names = list(self._voice_profile_role_name_to_id)
        self._voice_profile_role_combo = ctk.CTkComboBox(
            role_row,
            values=role_names,
            command=self._on_voice_profile_role_changed,
            state="readonly",
            width=240,
            height=32,
            font=(GUI_FONT_FAMILY, 11),
            dropdown_font=(GUI_FONT_FAMILY, 11),
            fg_color="#FFFFFF",
            border_color=BORDER_COLOR,
            button_color=SECONDARY_COLOR,
            button_hover_color="#A9DCD7",
            text_color=MAIN_TEXT,
        )
        self._voice_profile_role_combo.pack(side="left")
        self._voice_profile_role_combo.set(
            self._voice_profile_identity_names.get(self.current_identity, "智能保姆")
        )

        self._voice_profile_mapping_label = ctk.CTkLabel(
            content,
            text="当前映射：正在读取...",
            font=(GUI_FONT_FAMILY, 11),
            text_color=SECONDARY_TEXT,
            wraplength=690,
            justify="left",
        )
        self._voice_profile_mapping_label.pack(anchor="w", padx=18, pady=(0, 8))

        ctk.CTkLabel(
            content,
            text="选择音色",
            font=(GUI_FONT_FAMILY, 12, "bold"),
            text_color=MAIN_TEXT,
        ).pack(anchor="w", padx=18, pady=(2, 6))

        self._voice_profile_voice_var = ctk.StringVar(value="")
        self._voice_profile_voice_scroll = ctk.CTkScrollableFrame(
            content,
            fg_color="#FAFCFC",
            corner_radius=6,
            border_width=1,
            border_color=BORDER_COLOR,
            height=250,
        )
        self._voice_profile_voice_scroll.pack(
            fill="both",
            expand=True,
            padx=18,
            pady=(0, 10),
        )
        ctk.CTkLabel(
            self._voice_profile_voice_scroll,
            text="正在加载远端音色...",
            font=(GUI_FONT_FAMILY, 11),
            text_color=SECONDARY_TEXT,
        ).pack(anchor="w", padx=10, pady=12)

        self._voice_profile_status_label = ctk.CTkLabel(
            content,
            text="正在连接远端音色库...",
            font=(GUI_FONT_FAMILY, 11),
            text_color=SECONDARY_TEXT,
            wraplength=690,
            justify="left",
        )
        self._voice_profile_status_label.pack(anchor="w", padx=18, pady=(0, 8))

        controls = ctk.CTkFrame(content, fg_color="transparent")
        controls.pack(fill="x", padx=18, pady=(2, 16))
        self._voice_profile_refresh_btn = ctk.CTkButton(
            controls,
            text="刷新音色库",
            command=self._refresh_voice_profile_settings,
            width=120,
            height=34,
            fg_color=SECONDARY_COLOR,
            hover_color="#A9DCD7",
            text_color=MAIN_TEXT,
            font=(GUI_FONT_FAMILY, 11, "bold"),
        )
        self._voice_profile_refresh_btn.pack(side="left")
        self._voice_profile_save_btn = ctk.CTkButton(
            controls,
            text="保存并应用",
            command=self._save_voice_profile_settings,
            width=120,
            height=34,
            fg_color=PRIMARY_COLOR,
            hover_color="#F0B8CD",
            text_color=MAIN_TEXT,
            font=(GUI_FONT_FAMILY, 11, "bold"),
        )
        self._voice_profile_save_btn.pack(side="right", padx=(8, 0))
        ctk.CTkButton(
            controls,
            text="关闭",
            command=self.hide_voice_profile_settings,
            width=90,
            height=34,
            fg_color="#FFFFFF",
            hover_color="#F3F3F3",
            text_color=MAIN_TEXT,
            border_width=1,
            border_color=BORDER_COLOR,
            font=(GUI_FONT_FAMILY, 11),
        ).pack(side="right")

        self._refresh_voice_profile_settings()

    def hide_voice_profile_settings(self):
        window = self._voice_profile_window
        self._voice_profile_window = None
        self._voice_profile_status_label = None
        self._voice_profile_mapping_label = None
        self._voice_profile_role_combo = None
        self._voice_profile_role_name_to_id = {}
        self._voice_profile_identity_names = {}
        self._voice_profile_voice_scroll = None
        self._voice_profile_voice_var = None
        self._voice_profile_voice_buttons = []
        self._voice_profile_available_ids = set()
        self._voice_profile_original_mappings = {}
        self._voice_profile_loading = False
        try:
            if window is not None and window.winfo_exists():
                window.destroy()
        except Exception:
            pass

    def _refresh_voice_profile_settings(self):
        if self._voice_profile_loading:
            return
        try:
            self._ui_ensure_baby_system()
            system = self._system
        except Exception as exc:
            self._set_voice_profile_status(f"初始化音色设置失败: {exc}", ERROR_COLOR)
            return

        self._voice_profile_loading = True
        self._set_voice_profile_controls_enabled(False)
        self._set_voice_profile_status("正在从远端数据库读取音色列表...", SECONDARY_TEXT)

        def _worker():
            try:
                snapshot = system.get_identity_voice_settings(refresh=True)
                self.after(0, lambda data=snapshot: self._apply_voice_profile_snapshot(data))
            except Exception as exc:
                self.after(
                    0,
                    lambda message=str(exc): self._finish_voice_profile_error(message),
                )

        threading.Thread(
            target=_worker,
            daemon=True,
            name="VoiceProfileCatalogThread",
        ).start()

    def _apply_voice_profile_snapshot(self, snapshot, success_message=""):
        options = list(snapshot.get("options") or [])
        mappings = dict(snapshot.get("mappings") or {})
        scroll = self._voice_profile_voice_scroll
        if scroll is None:
            return

        for child in scroll.winfo_children():
            child.destroy()
        self._voice_profile_voice_buttons = []
        self._voice_profile_available_ids = set()

        for option in options:
            voice_id = str(option.get("voice_id") or "").strip()
            label = str(option.get("label") or voice_id).strip()
            if not voice_id or not label:
                continue
            self._voice_profile_available_ids.add(voice_id)
            button = ctk.CTkRadioButton(
                scroll,
                text=label,
                variable=self._voice_profile_voice_var,
                value=voice_id,
                command=self._on_voice_profile_voice_changed,
                width=650,
                height=30,
                font=(GUI_FONT_FAMILY, 11),
                text_color=MAIN_TEXT,
                fg_color=PRIMARY_COLOR,
                hover_color=SECONDARY_COLOR,
            )
            button.pack(fill="x", padx=10, pady=4)
            self._voice_profile_voice_buttons.append(button)

        if not self._voice_profile_voice_buttons:
            ctk.CTkLabel(
                scroll,
                text="远端音色库为空，请先在后端创建音色。",
                font=(GUI_FONT_FAMILY, 11),
                text_color=WARNING_COLOR,
            ).pack(anchor="w", padx=10, pady=12)

        self._voice_profile_original_mappings = mappings
        self._voice_profile_loading = False
        self._set_voice_profile_controls_enabled(True)
        self._sync_voice_profile_role_selection()

        missing = list(snapshot.get("missing_identity_ids") or [])
        if success_message:
            status = success_message
            color = SUCCESS_COLOR
        elif missing:
            names = "、".join(
                self._voice_profile_identity_names.get(item, item)
                for item in missing
            )
            status = (
                f"已读取 {len(self._voice_profile_available_ids)} 个远端音色；"
                f"{names} 当前音色已失效，可选择角色后重新配置。"
            )
            color = WARNING_COLOR
        else:
            status = (
                f"已读取 {len(self._voice_profile_available_ids)} 个远端音色，"
                "可使用鼠标滚轮上下查看。"
            )
            color = SUCCESS_COLOR
        self._set_voice_profile_status(status, color)

    def _selected_voice_profile_identity_id(self):
        combo = self._voice_profile_role_combo
        if combo is None:
            return ""
        return self._voice_profile_role_name_to_id.get(str(combo.get() or "").strip(), "")

    def _on_voice_profile_role_changed(self, _selected_name=None):
        self._sync_voice_profile_role_selection()

    def _sync_voice_profile_role_selection(self):
        identity_id = self._selected_voice_profile_identity_id()
        voice_id = str(self._voice_profile_original_mappings.get(identity_id) or "").strip()
        if self._voice_profile_voice_var is not None:
            self._voice_profile_voice_var.set(
                voice_id if voice_id in self._voice_profile_available_ids else ""
            )
        identity_name = self._voice_profile_identity_names.get(identity_id, identity_id)
        label = self._voice_profile_mapping_label
        if label is None:
            return
        if not voice_id:
            text = f"当前映射：{identity_name}尚未配置音色"
            color = WARNING_COLOR
        elif voice_id not in self._voice_profile_available_ids:
            text = f"当前映射：{identity_name} -> {voice_id}（远端已失效）"
            color = WARNING_COLOR
        else:
            text = f"当前映射：{identity_name} -> {voice_id}"
            color = SECONDARY_TEXT
        try:
            if label.winfo_exists():
                label.configure(text=normalize_gui_text(text), text_color=color)
        except Exception:
            pass

    def _on_voice_profile_voice_changed(self):
        identity_id = self._selected_voice_profile_identity_id()
        voice_id = ""
        if self._voice_profile_voice_var is not None:
            voice_id = str(self._voice_profile_voice_var.get() or "").strip()
        identity_name = self._voice_profile_identity_names.get(identity_id, identity_id)
        if identity_name and voice_id:
            self._set_voice_profile_status(
                f"已选择 {identity_name} -> {voice_id}，点击“保存并应用”生效。",
                SECONDARY_TEXT,
            )

    def _save_voice_profile_settings(self):
        if self._voice_profile_loading:
            return
        identity_id = self._selected_voice_profile_identity_id()
        voice_id = ""
        if self._voice_profile_voice_var is not None:
            voice_id = str(self._voice_profile_voice_var.get() or "").strip()
        if not identity_id:
            self._set_voice_profile_status("请选择要应用音色的角色。", ERROR_COLOR)
            return
        if not voice_id or voice_id not in self._voice_profile_available_ids:
            self._set_voice_profile_status("请从远端音色列表选择一个有效音色。", ERROR_COLOR)
            return
        if voice_id == self._voice_profile_original_mappings.get(identity_id):
            self._set_voice_profile_status("该角色已经使用这个音色。", SECONDARY_TEXT)
            return

        system = getattr(self, "_system", None)
        if system is None:
            self._set_voice_profile_status("系统尚未初始化。", ERROR_COLOR)
            return
        self._voice_profile_loading = True
        self._set_voice_profile_controls_enabled(False)
        identity_name = self._voice_profile_identity_names.get(identity_id, identity_id)
        self._set_voice_profile_status(
            f"正在保存并应用 {identity_name} 音色...",
            SECONDARY_TEXT,
        )

        def _worker():
            try:
                snapshot = system.save_identity_voice_settings({identity_id: voice_id})
                self.after(
                    0,
                    lambda data=snapshot: self._apply_voice_profile_snapshot(
                        data,
                        success_message=f"{identity_name}音色已保存并立即生效。",
                    ),
                )
            except Exception as exc:
                self.after(
                    0,
                    lambda message=str(exc): self._finish_voice_profile_error(message),
                )

        threading.Thread(
            target=_worker,
            daemon=True,
            name="VoiceProfileSaveThread",
        ).start()

    def _finish_voice_profile_error(self, message):
        self._voice_profile_loading = False
        self._set_voice_profile_controls_enabled(True)
        self._set_voice_profile_status(message, ERROR_COLOR)

    def _set_voice_profile_controls_enabled(self, enabled):
        button_state = "normal" if enabled else "disabled"
        for name in ("_voice_profile_refresh_btn", "_voice_profile_save_btn"):
            button = getattr(self, name, None)
            try:
                if button is not None and button.winfo_exists():
                    button.configure(state=button_state)
            except Exception:
                pass
        combo = self._voice_profile_role_combo
        try:
            if combo is not None and combo.winfo_exists():
                combo.configure(state="readonly" if enabled else "disabled")
        except Exception:
            pass
        for button in self._voice_profile_voice_buttons:
            try:
                if button.winfo_exists():
                    button.configure(state=button_state)
            except Exception:
                pass

    def _set_voice_profile_status(self, text, color):
        label = self._voice_profile_status_label
        try:
            if label is not None and label.winfo_exists():
                label.configure(text=normalize_gui_text(text), text_color=color)
        except Exception:
            pass

    def _setup_baby_state_simulation_block(self):
        """设置婴儿状态模拟按钮区域"""
        simulation_frame = ctk.CTkFrame(
            self.radar_frame,
            fg_color=MODULE_BACKGROUND,
            corner_radius=8,
            border_width=1,
            border_color=BORDER_COLOR,
        )
        simulation_frame.pack(side="bottom", padx=15, pady=(5, 10), fill="both", expand=True)

        simulation_header = ctk.CTkLabel(
            simulation_frame,
            text="婴儿状态模拟 (开发测试用)",
            font=(GUI_FONT_FAMILY, 11, "bold"),
            text_color=MAIN_TEXT,
        )
        simulation_header.pack(anchor="w", padx=10, pady=(8, 5))

        # 获取所有状态配置
        all_states = BabyStateConfig.get_all_states()

        # 创建滚动区域以容纳多个按钮
        scroll_container = ctk.CTkScrollableFrame(
            simulation_frame,
            fg_color="transparent",
            height=150
        )
        scroll_container.pack(fill="both", expand=True, padx=10, pady=(0, 8))

        # 为每个状态创建模拟按钮
        for state_id in all_states:
            state_config = BabyStateConfig.get_state_config(state_id)
            state_name = state_config.get("name", state_id)
            state_emoji = state_config.get("emoji", "状态")

            btn = ctk.CTkButton(
                scroll_container,
                text=f"{state_emoji} {state_name}",
                command=lambda sid=state_id: self._simulate_baby_state(sid),
                font=(GUI_FONT_FAMILY, 10),
                fg_color=ACCENT_COLOR,
                hover_color="#FFEB85",
                text_color=MAIN_TEXT,
                corner_radius=6,
                height=28,
            )
            btn.pack(fill="x", pady=2)

        self.right_panel = ctk.CTkFrame(self.main_container, fg_color="transparent")
        self.right_panel.grid(row=0, column=1, sticky="nsew")

        self.status_card = ctk.CTkFrame(
            self.right_panel,
            fg_color=MODULE_BACKGROUND,
            corner_radius=12,
            border_width=1,
            border_color=BORDER_COLOR,
        )
        self.status_card.pack(fill="x", pady=(0, 20))

        status_title = ctk.CTkLabel(
            self.status_card,
            text="系统状态",
            font=(GUI_FONT_FAMILY, 16, "bold"),
            text_color=MAIN_TEXT,
        )
        status_title.pack(anchor="w", padx=20, pady=(15, 5))

        self.status_main_label = ctk.CTkLabel(
            self.status_card,
            text="睡眠中",
            font=(GUI_FONT_FAMILY, 24, "bold"),
            text_color=SUCCESS_COLOR,
        )
        self.status_main_label.pack(anchor="w", padx=20, pady=10)

        self.status_detail_label = ctk.CTkLabel(
            self.status_card,
            text="宝宝正在安静睡眠",
            font=(GUI_FONT_FAMILY, 14),
            text_color=SECONDARY_TEXT,
        )
        self.status_detail_label.pack(anchor="w", padx=20, pady=(0, 15))

        # 视觉数据展示卡片
        self.vision_card = ctk.CTkFrame(
            self.right_panel,
            fg_color=MODULE_BACKGROUND,
            corner_radius=12,
            border_width=1,
            border_color=BORDER_COLOR,
        )
        self.vision_card.pack(fill="both", expand=True, pady=(0, 20))

        vision_title = ctk.CTkLabel(
            self.vision_card,
            text="视觉分析",
            font=(GUI_FONT_FAMILY, 16, "bold"),
            text_color=MAIN_TEXT,
        )
        vision_title.pack(anchor="w", padx=20, pady=(15, 5))

        # 视觉数据滚动区域
        self.vision_scroll_frame = ctk.CTkScrollableFrame(
            self.vision_card,
            fg_color=MAIN_BACKGROUND,
            corner_radius=8,
            border_width=1,
            border_color=BORDER_COLOR,
            height=200
        )
        self.vision_scroll_frame.pack(fill="both", expand=True, padx=15, pady=10)

        # 存储视觉数据项的列表
        self.vision_items = []
        self.max_vision_items = 10  # 最多显示10条
        self._vision_panel = VisionPanelUpdater(
            self.vision_scroll_frame,
            VisionPanelStyles(
                module_background=MODULE_BACKGROUND,
                main_text=MAIN_TEXT,
                secondary_text=SECONDARY_TEXT,
                border_color=BORDER_COLOR,
            ),
            max_items=self.max_vision_items,
        )

        self.log_card = ctk.CTkFrame(
            self.right_panel,
            fg_color=MODULE_BACKGROUND,
            corner_radius=12,
            border_width=1,
            border_color=BORDER_COLOR,
        )
        self.log_card.pack(fill="both", expand=True, pady=(0, 20))

        log_title = ctk.CTkLabel(
            self.log_card,
            text="系统日志",
            font=(GUI_FONT_FAMILY, 16, "bold"),
            text_color=MAIN_TEXT,
        )
        log_title.pack(anchor="w", padx=20, pady=(15, 5))

        self.log_textbox = ctk.CTkTextbox(
            self.log_card,
            fg_color=MAIN_BACKGROUND,
            text_color=MAIN_TEXT,
            font=(GUI_FONT_FAMILY, 12),
            corner_radius=8,
            border_width=1,
            border_color=BORDER_COLOR,
        )
        self.log_textbox.pack(fill="both", expand=True, padx=15, pady=10)



    def log_msg(self, msg):
        now = datetime.now()
        time_str = now.strftime("%H:%M:%S")
        self._append_runtime_log(now.strftime("%Y-%m-%d %H:%M:%S"), msg)
        display_msg = normalize_gui_text(msg)

        def _update():
            try:
                if self.winfo_exists():
                    try:
                        at_bottom = self.log_textbox.yview()[1] >= 0.98
                    except Exception:
                        at_bottom = True
                    self.log_textbox.insert("end", f"[{time_str}] {display_msg}\n")
                    if at_bottom:
                        self.log_textbox.see("end")
            except Exception:
                pass

        try:
            self.after(0, _update)
        except Exception:
            pass

    def update_vision_data(self, vision_items: list):
        """更新视觉数据展示区域

        Args:
            vision_items: 视觉数据列表，每项包含 id, imgcontent, timestamp, imgurl, videofile
        """
        with self._vision_ui_lock:
            self._pending_vision_items = list(vision_items or [])
            if self._vision_update_after_id is not None:
                return
            self._vision_update_after_id = "pending"

        def _update():
            with self._vision_ui_lock:
                items = self._pending_vision_items or []
                self._pending_vision_items = None
                self._vision_update_after_id = None
            try:
                if not self.winfo_exists():
                    return
                panel = getattr(self, "_vision_panel", None)
                if panel is not None:
                    panel.update(items)
            except Exception as e:
                try:
                    self.log_msg(f"视觉分析界面更新异常: {e}")
                except Exception:
                    pass

        try:
            after_id = self.after(80, _update)
            with self._vision_ui_lock:
                if self._vision_update_after_id == "pending":
                    self._vision_update_after_id = after_id
        except Exception:
            with self._vision_ui_lock:
                self._vision_update_after_id = None

    def update_radar_data(self, radar_data: dict):
        """更新雷达数据展示

        Args:
            radar_data: 雷达数据字典
        """
        def _update():
            lbls = getattr(self, "radar_data_labels", None) or {}
            if not lbls:
                return
            try:
                _body()
            except Exception as e:
                try:
                    self.log_msg(f"雷达界面更新异常: {e}")
                except Exception:
                    pass

        def _body():
            # 更新心率
            heart_rate = radar_data.get('heart_rate')
            if heart_rate is not None:
                self.radar_data_labels['heart_rate'].configure(text=f"{heart_rate} BPM")

            # 更新呼吸率
            breath_rate = radar_data.get('breath_rate')
            if breath_rate is not None:
                self.radar_data_labels['breath_rate'].configure(text=f"{breath_rate} RPM")

            # 更新距离
            distance = radar_data.get('distance')
            if distance is not None:
                self.radar_data_labels['distance'].configure(text=f"{distance} cm")

            # 更新运动状态
            movement = radar_data.get('movement')
            if movement is not None:
                movement_text = "运动" if movement > 1 else "静止"
                self.radar_data_labels['movement'].configure(text=movement_text)

            # 更新存在状态
            presence = radar_data.get('presence')
            if presence is not None:
                presence_text = "有人" if presence == 1 else "无人"
                self.radar_data_labels['presence'].configure(text=presence_text)

            # 检查数据是否为历史数据
            is_historical = radar_data.get('is_historical', False)
            timestamp = radar_data.get('timestamp', '')

            # 更新标题
            if is_historical:
                self.radar_title.configure(
                    text=f"毫米波雷达 (历史数据)",
                    text_color=WARNING_COLOR
                )
                self.radar_status_label.configure(
                    text=f"历史数据 ({timestamp})\n数据可能不是实时的",
                    text_color=WARNING_COLOR,
                    justify="center"
                )
            else:
                self.radar_title.configure(
                    text="毫米波雷达 (实时数据)",
                    text_color=MAIN_TEXT
                )
                self.radar_status_label.configure(
                    text="实时数据",
                    text_color=SUCCESS_COLOR
                )

        self.after(0, _update)

    def update_status_ui(self, status_text, color):
        safe_status = normalize_gui_text(status_text)
        self.after(0, lambda: self.status_main_label.configure(text=safe_status, text_color=color))

        detail_map = {
            "睡眠中": "系统处于待机状态",
            "聆听指令...": "正在等待您的指令",
            "思考中...": "正在处理您的请求",
            "回复中...": "正在播放回复",
            "监控/待机": "系统处于待机状态",
        }

        compact_status = safe_status
        for prefix in ("[睡眠] ", "[聆听] ", "[思考] ", "[回复] ", "[监控] "):
            compact_status = compact_status.replace(prefix, "")
        detail = detail_map.get(compact_status, "系统运行中")
        self.after(0, lambda: self.status_detail_label.configure(text=detail))

    def open_music_manager(self):
        """打开本地音乐管理前端。"""
        try:
            if self._music_manager_process and self._music_manager_process.poll() is None:
                self.log_msg("[UI] 本地音乐管理窗口已打开")
                return

            project_root = Path(__file__).resolve().parent.parent
            script_path = project_root / "scripts" / "music_manager_ui.py"
            if not script_path.exists():
                self.log_msg(f"❌ 本地音乐管理脚本不存在: {script_path}")
                return

            self._music_manager_process = subprocess.Popen(
                [sys.executable, str(script_path)],
                cwd=str(project_root),
            )
            self.log_msg("[UI] 已打开本地音乐管理窗口")
        except Exception as e:
            self.log_msg(f"❌ 打开本地音乐管理失败: {e}")

    def toggle_music_voice_control(self):
        """启动/停止由主程序托管的音乐语音控制。"""
        try:
            self._ui_ensure_baby_system()

            uni = getattr(self._system, "music_unifies_voice_assistant", lambda: True)()
            btn_w = getattr(self, "music_voice_btn", None)
            merged_visual = btn_w is not None and "并入" in str(btn_w.cget("text") or "")

            if self._system.is_music_voice_control_running():
                self._system.stop_music_voice_control()
                if hasattr(self, "music_voice_btn"):
                    self.music_voice_btn.configure(text="音乐语音", fg_color=ACCENT_COLOR)
            elif uni and merged_visual:
                self._system.stop_music_voice_control()
            else:
                self._system.start_music_voice_control()
                if self._system.is_music_voice_control_running() and hasattr(self, "music_voice_btn"):
                    self.music_voice_btn.configure(text="⏹ 音乐语音", fg_color=PRIMARY_COLOR)
        except Exception as e:
            self.log_msg(f"❌ 音乐语音控制操作失败: {e}")

    def _music_voice_tips_text(self):
        return (
            "语音唤醒词\n\n"
            "   - 小宝助手\n"
            "   - 小度小度\n"
            "   - 宝宝助手\n"
            "   - 智能保姆\n\n"
            "音色切换（支持近义表达）\n\n"
            "   - 切换为父亲音色 / 换成爸爸的声音 / 使用爹地声线\n"
            "   - 切换为母亲音色 / 换成妈妈的声音 / 用妈咪说话\n"
            "   - 切换为保姆音色 / 换成保姆阿姨的声音 / 使用育儿嫂角色\n\n"
            "组合指令（可连续执行）\n\n"
            "   - 切换成妈妈音色并把声音调低\n"
            "   - 用爸爸声音并播放下一首\n"
            "   - 声音调大一点，然后换成保姆音色\n\n"
            "音乐与故事\n\n"
            "   - 播放音乐\n"
            "   - 播放睡眠音乐 / 播放睡眠第一首 / 来点哄睡音乐\n"
            "   - 播放学习音乐 / 播放学习第一首\n"
            "   - 下一首 / 切下一首 / 换一首 / 切歌\n"
            "   - 上一首 / 切上一首\n"
            "   - 暂停 / 暂停一下\n"
            "   - 继续播放\n"
            "   - 停止播放 / 别播了\n"
            "   - 讲个故事 / 讲一个睡前故事"
        )

    def show_music_voice_tips(self, event=None):
        self.hide_music_voice_tips()

        tip = ctk.CTkToplevel(self)
        tip.title("语音指令")
        tip.resizable(False, False)
        tip.attributes("-topmost", True)
        tip.configure(fg_color=MAIN_BACKGROUND)
        tip.protocol("WM_DELETE_WINDOW", self.hide_music_voice_tips)

        x = self.music_voice_tip_btn.winfo_rootx() - 320
        y = self.music_voice_tip_btn.winfo_rooty() + 42
        tip.geometry(f"410x380+{max(10, x)}+{max(10, y)}")

        bubble = ctk.CTkFrame(
            tip,
            fg_color="#FFFFFF",
            corner_radius=24,
            border_width=2,
            border_color=BORDER_COLOR,
        )
        bubble.pack(fill="both", expand=True, padx=8, pady=8)

        title_row = ctk.CTkFrame(bubble, fg_color="transparent")
        title_row.pack(fill="x", padx=18, pady=(14, 6))

        ctk.CTkLabel(
            title_row,
            text="语音指令 Tips",
            font=(GUI_FONT_FAMILY, 14, "bold"),
            text_color=MAIN_TEXT,
        ).pack(side="left")

        controls = ctk.CTkFrame(title_row, fg_color="transparent")
        controls.pack(side="right")

        ctk.CTkButton(
            controls,
            text="▲",
            width=34,
            height=28,
            corner_radius=14,
            fg_color=SECONDARY_COLOR,
            hover_color="#A9DCD7",
            text_color=MAIN_TEXT,
            command=lambda: self._scroll_music_voice_tips(-5),
        ).pack(side="left", padx=(0, 6))

        ctk.CTkButton(
            controls,
            text="▼",
            width=34,
            height=28,
            corner_radius=14,
            fg_color=SECONDARY_COLOR,
            hover_color="#A9DCD7",
            text_color=MAIN_TEXT,
            command=lambda: self._scroll_music_voice_tips(5),
        ).pack(side="left", padx=(0, 6))

        ctk.CTkButton(
            controls,
            text="×",
            width=34,
            height=28,
            corner_radius=14,
            fg_color=ERROR_COLOR,
            hover_color="#D32F2F",
            text_color="#FFFFFF",
            command=self.hide_music_voice_tips,
        ).pack(side="left")

        text_box = ctk.CTkTextbox(
            bubble,
            font=(GUI_FONT_FAMILY, 12),
            text_color=MAIN_TEXT,
            fg_color="#FFF9F0",
            border_width=1,
            border_color=BORDER_COLOR,
            corner_radius=14,
            wrap="word",
        )
        text_box.pack(fill="both", expand=True, padx=18, pady=(0, 16))
        text_box.insert("1.0", self._music_voice_tips_text())
        text_box.configure(state="disabled")

        self._music_voice_tip_window = tip
        self._music_voice_tip_windows = [tip]
        self._music_voice_tip_textbox = text_box

    def hide_music_voice_tips(self, event=None):
        self._cancel_music_voice_tip_close()
        for window in list(self._music_voice_tip_windows):
            try:
                if window and window.winfo_exists():
                    window.destroy()
            except Exception:
                pass
        if self._music_voice_tip_window and self._music_voice_tip_window not in self._music_voice_tip_windows:
            try:
                if self._music_voice_tip_window.winfo_exists():
                    self._music_voice_tip_window.destroy()
            except Exception:
                pass
        self._music_voice_tip_window = None
        self._music_voice_tip_windows = []
        self._music_voice_tip_textbox = None

    def toggle_music_voice_tips(self):
        if self._music_voice_tip_window and self._music_voice_tip_window.winfo_exists():
            self.hide_music_voice_tips()
        else:
            self.show_music_voice_tips()

    def schedule_hide_music_voice_tips(self, event=None):
        self._cancel_music_voice_tip_close()
        self._music_voice_tip_close_job = self.after(180, self._hide_music_voice_tips_if_pointer_outside)

    def _track_music_voice_tip_pointer(self, event=None):
        if self._music_voice_tip_window and self._music_voice_tip_window.winfo_exists():
            self.schedule_hide_music_voice_tips()

    def _cancel_music_voice_tip_close(self, event=None):
        if self._music_voice_tip_close_job:
            try:
                self.after_cancel(self._music_voice_tip_close_job)
            except Exception:
                pass
            self._music_voice_tip_close_job = None

    def _hide_music_voice_tips_if_pointer_outside(self):
        self._music_voice_tip_close_job = None
        pointer_x = self.winfo_pointerx()
        pointer_y = self.winfo_pointery()

        if self._point_in_widget(pointer_x, pointer_y, self.music_voice_tip_btn):
            return
        if self._music_voice_tip_window and self._music_voice_tip_window.winfo_exists():
            if self._point_in_widget(pointer_x, pointer_y, self._music_voice_tip_window):
                return
        self.hide_music_voice_tips()

    @staticmethod
    def _point_in_widget(x, y, widget):
        if not widget or not widget.winfo_exists():
            return False
        left = widget.winfo_rootx()
        top = widget.winfo_rooty()
        right = left + widget.winfo_width()
        bottom = top + widget.winfo_height()
        return left <= x <= right and top <= y <= bottom

    def _scroll_music_voice_tips(self, units):
        if self._music_voice_tip_textbox and self._music_voice_tip_textbox.winfo_exists():
            self._music_voice_tip_textbox.yview_scroll(units, "units")

    def manual_speak(self, text):
        if self.is_monitoring:
            self.log_msg(f"[UI] 发送安抚指令: {text}")
            if hasattr(self, 'redis_client'):
                command = SoothingCommand(command="play_text_to_speech", text=text).to_dict()
                self.redis_client.publish(SOOTHING_COMMANDS_CHANNEL, command)
        else:
            self.log_msg("请先点击'开始监控'")

    def toggle_monitoring(self):
        if not self.is_monitoring:
            self.is_monitoring = True
            self.monitor_btn.configure(
                text="⏹ 停止监控",
                fg_color=ACCENT_COLOR,
                hover_color="#FFEB85"
            )

            self._start_video_capture_async()
            self.animate_radar()

            self.log_msg(f"[DEBUG] toggle_monitoring: 检查 _system 属性")
            if not hasattr(self, '_system') or self._system is None:
                self.log_msg(f"[DEBUG] 创建新的 BabyAgentSystem 实例")
                self._system = self._create_baby_system()
                self._system_initialized = True
                self._system.start()
                try:
                    self._system.redis_client.client.ping()
                    if self._system.redis_client.is_using_in_memory():
                        self.log_msg("⚠️ Redis 未启动，已切换到本地内存消息模式")
                    else:
                        self.log_msg("✅ Redis 连接成功！")
                except Exception as e:
                    self.log_msg(f"❌ Redis 连接失败: {e}")
            else:
                self.log_msg(f"[DEBUG] _system 已存在，实例ID: {id(self._system)}")

            voice_started = bool(getattr(self._system, "_voice_assistant_started", False))
            voice_starting = bool(getattr(self._system, "_voice_assistant_starting", False))
            if not voice_started and not voice_starting:
                self.log_msg(f"[DEBUG] 后台启动语音助手")

                def _start_voice():
                    try:
                        self._system.start_voice_assistant()
                    except Exception as e:
                        self.log_msg(f"语音助手后台启动异常: {e}")

                threading.Thread(target=_start_voice, daemon=True, name="VoiceAssistantStartupThread").start()
            elif voice_starting:
                self.log_msg("语音助手正在启动中，跳过重复启动")
            else:
                self.log_msg("语音助手已启动，跳过")
            self.log_msg("✅ 监控已启动")

        else:
            self.is_monitoring = False
            self._video_stopping = True
            self.monitor_btn.configure(
                text="开始监控",
                fg_color=SECONDARY_COLOR,
                hover_color="#00a896"
            )

            self._release_video_capture_async()
            self.video_label.configure(image=None, text="")

            self.log_msg("监控画面已停止，后台语音服务保持运行。")
            self.update_status_ui("睡眠中", SUCCESS_COLOR)

    def _release_video_capture_async(self):
        self._video_capture_opening = False

        def _release():
            try:
                with self._video_stream_lock:
                    stream = self.video_stream
                    self.video_stream = None
                if stream:
                    stream.stop()
            except Exception as e:
                self.log_msg(f"释放摄像头失败: {e}")
            finally:
                self._video_stopping = False

        threading.Thread(target=_release, daemon=True, name="CameraReleaseThread").start()

    def _start_video_capture_async(self):
        if self._video_capture_opening:
            return
        self._video_capture_opening = True
        self.video_label.configure(text="摄像头启动中...")

        def _open_camera():
            stream = None
            try:
                stream = LatestFrameVideoStream.open(
                    self._video_camera_config,
                    log=self.log_msg,
                ).start()
                result = stream.result
                self._video_capture_width = result.width or self._video_capture_width
                self._video_capture_height = result.height or self._video_capture_height
                with self._video_stream_lock:
                    old_stream = self.video_stream
                    self.video_stream = stream
                if old_stream:
                    try:
                        old_stream.stop()
                    except Exception:
                        pass
                self._video_capture_opening = False
                self._video_last_perf_log = time.time()
                self._video_slow_frames = 0
                self._video_frames_seen = 0
                self.log_msg(
                    "✅ 异步摄像头已打开："
                    f"{result.source_label} "
                    f"{self._video_capture_width}x{self._video_capture_height}@{self._video_target_fps}fps，"
                    f"界面预览≤{self._video_display_max_width}x{self._video_display_max_height}"
                )
                if self.is_monitoring and (not self._video_thread or not self._video_thread.is_alive()):
                    self._video_thread = threading.Thread(target=self.video_loop, daemon=True, name="CameraPreviewThread")
                    self._video_thread.start()
            except Exception as e:
                if stream:
                    try:
                        stream.stop()
                    except Exception:
                        pass
                self._video_capture_opening = False
                self.is_monitoring = False
                try:
                    self.after(0, lambda: self.monitor_btn.configure(
                        text="开始监控",
                        fg_color=SECONDARY_COLOR,
                        hover_color="#00a896",
                    ))
                    self.after(0, lambda msg=str(e): self.video_label.configure(image=None, text=f"摄像头启动失败: {msg}"))
                except Exception:
                    pass
                self.log_msg(f"摄像头启动失败: {e}")

        threading.Thread(target=_open_camera, daemon=True, name="CameraOpenThread").start()

    def video_loop(self):
        last_update_time = time.time()
        update_interval = 1.0 / max(1, int(self._video_target_fps))

        while self.is_monitoring:
            try:
                if not self.winfo_exists():
                    break
                window_state = self.state()
            except Exception:
                break

            if window_state == 'iconic':
                time.sleep(0.5)
                continue

            if self.is_configuring:
                time.sleep(0.1)
                continue

            current_time = time.time()
            if current_time - last_update_time < update_interval:
                time.sleep(0.01)
                continue

            frame_start = time.perf_counter()
            update_reserved = False
            try:
                with self._video_stream_lock:
                    stream = self.video_stream
                    opening = self._video_capture_opening
                if not stream:
                    if opening:
                        time.sleep(0.05)
                        continue
                    break
                if not stream.is_opened():
                    break
                frame = stream.read(wait_timeout_sec=0.2)
                if frame is None:
                    time.sleep(0.03)
                    continue

                frame = cv2.flip(frame, 1)

                if hasattr(self, '_system') and hasattr(self._system, 'video_agent'):
                    try:
                        processed_frame, faces = self._system.video_agent.process_frame(frame)
                    except Exception as e:
                        try:
                            self.after(0, lambda msg=str(e): self.log_msg(f"[摄像头] 帧处理异常: {msg}"))
                        except Exception:
                            pass
                        processed_frame = frame
                else:
                    processed_frame = frame

                if processed_frame is None or not hasattr(processed_frame, 'shape'):
                    processed_frame = frame

                with self._video_update_lock:
                    if self._video_update_pending:
                        last_update_time = current_time
                        continue
                    self._video_update_pending = True
                    update_reserved = True

                frame_rgb = cv2.cvtColor(processed_frame, cv2.COLOR_BGR2RGB)
                img = Image.fromarray(frame_rgb)

                new_width, new_height = self._video_preview_target_size(img.width, img.height)

                if img.size != (new_width, new_height):
                    img = img.resize((new_width, new_height), Image.Resampling.BILINEAR)

                ctk_img = ctk.CTkImage(light_image=img, dark_image=img, size=(new_width, new_height))

                def _update_video():
                    try:
                        if self.is_monitoring and self.winfo_exists() and self.state() != 'iconic' and not self.is_configuring:
                            self.video_label.configure(image=ctk_img, text="")
                            self.video_label.image = ctk_img
                    except Exception:
                        pass
                    finally:
                        with self._video_update_lock:
                            self._video_update_pending = False

                try:
                    self.after(0, _update_video)
                    update_reserved = False
                except Exception:
                    with self._video_update_lock:
                        self._video_update_pending = False
                    break
                last_update_time = current_time
                elapsed = time.perf_counter() - frame_start
                self._video_frames_seen += 1
                if elapsed > 0.12:
                    self._video_slow_frames += 1
                now = time.time()
                if now - self._video_last_perf_log >= 10.0:
                    fps = self._video_frames_seen / max(0.001, now - self._video_last_perf_log)
                    slow = self._video_slow_frames
                    capture_stats = stream.stats()
                    self._video_frames_seen = 0
                    self._video_slow_frames = 0
                    self._video_last_perf_log = now
                    self.log_msg(
                        f"[摄像头] 预览约 {fps:.1f} FPS，"
                        f"采集约 {capture_stats.fps:.1f} FPS，"
                        f"慢帧 {slow} 次/10s"
                    )
            except Exception as e:
                if update_reserved:
                    with self._video_update_lock:
                        self._video_update_pending = False
                try:
                    self.after(0, lambda msg=str(e): self.log_msg(f"[摄像头] 预览循环异常（已跳过本帧）: {msg}"))
                except Exception:
                    pass
                time.sleep(0.05)

            time.sleep(0.01)

        if not self._video_stopping:
            self._release_video_capture_async()

    def _video_preview_target_size(self, image_width: int, image_height: int) -> tuple[int, int]:
        max_width = self._video_display_max_width
        max_height = self._video_display_max_height
        try:
            frame_width = int(self.video_frame.winfo_width()) - 20
            frame_height = int(self.video_frame.winfo_height()) - 20
            if frame_width >= MIN_VIDEO_PREVIEW_WIDTH:
                max_width = min(max_width, frame_width)
            if frame_height >= MIN_VIDEO_PREVIEW_HEIGHT:
                max_height = min(max_height, frame_height)
        except Exception:
            pass

        max_width = max(1, int(max_width))
        max_height = max(1, int(max_height))
        img_ratio = max(1, image_width) / max(1, image_height)
        target_ratio = max_width / max_height

        if img_ratio > target_ratio:
            new_width = max_width
            new_height = int(new_width / img_ratio)
        else:
            new_height = max_height
            new_width = int(new_height * img_ratio)
        return max(1, new_width), max(1, new_height)

    def on_window_configure(self, event):
        if getattr(event, "widget", None) is not self:
            return
        new_size = (int(getattr(event, "width", 0) or 0), int(getattr(event, "height", 0) or 0))
        if new_size == self._last_window_size:
            return
        previous_size = self._last_window_size
        self._last_window_size = new_size
        if previous_size is None:
            return
        if abs(new_size[0] - previous_size[0]) < 2 and abs(new_size[1] - previous_size[1]) < 2:
            return

        current_time = time.time()
        if current_time - self.last_configure_time < 0.1:
            return
        self.last_configure_time = current_time

        self.is_configuring = True
        if self._window_configure_after_id is not None:
            try:
                self.after_cancel(self._window_configure_after_id)
            except Exception:
                pass

        def mark_configure_done():
            self.is_configuring = False
            self._window_configure_after_id = None

        self._window_configure_after_id = self.after(120, mark_configure_done)

    def on_close(self):
        self.is_monitoring = False
        self.hide_music_voice_tips()
        self.hide_voice_profile_settings()
        self._release_video_capture_async()

        def _cleanup_system():
            try:
                if hasattr(self, "_system") and self._system is not None:
                    self._system.stop()
            except Exception as e:
                print(f"关闭程序时清理资源失败: {e}")

        threading.Thread(target=_cleanup_system, daemon=True, name="AppCleanupThread").start()
        try:
            self.after(150, self.destroy)
        except Exception as e:
            print(f"关闭程序时清理资源失败: {e}")
            self.destroy()

    def animate_radar(self):
        """雷达动画已替换为实时数据显示，保留此方法以保持兼容性"""
        if not self.is_monitoring:
            return

        if self.state() == 'iconic':
            self.after(500, self.animate_radar)
            return

        if self.is_configuring:
            self.after(200, self.animate_radar)
            return

        # 保持方法存在但不执行任何操作
        self.after(500, self.animate_radar)

    def _simulate_crying_event(self):
        """模拟婴儿哭泣事件(保留旧接口)"""
        self._simulate_baby_state("crying")

    def _simulate_baby_state(self, state_id: str):
        """模拟婴儿状态事件"""
        state_config = BabyStateConfig.get_state_config(state_id)
        state_name = state_config.get("name", state_id) if state_config else state_id

        self.log_msg(f"[UI] 模拟状态: {state_name} ({state_id})")

        if hasattr(self, 'redis_client') and self.redis_client:
            event = BabyStateEvent(
                state_id=state_id,
                timestamp=time.time(),
                source="ui_simulation",
            ).to_dict()
            self.redis_client.publish(LANGGRAPH_INPUT_CHANNEL, event)
            self.log_msg(f"[UI] 已发送状态事件到 LangGraph 编排器")
        else:
            self.log_msg("[UI] Redis client 未就绪,请先启动监控")

    def _initialize_system(self):
        """初始化 BabyAgentSystem"""
        try:
            self.log_msg("[DEBUG] 正在初始化 BabyAgentSystem...")
            self._system = self._create_baby_system()
            self._system_initialized = True
            self._system.start()
            try:
                self._system.redis_client.client.ping()
                if self._system.redis_client.is_using_in_memory():
                    self.log_msg("⚠️ Redis 未启动，已切换到本地内存消息模式")
                else:
                    self.log_msg("✅ Redis 连接成功！")
            except Exception as e:
                self.log_msg(f"❌ Redis 连接失败: {e}")
            # 启动雷达数据更新
            self._start_radar_data_update()
        except Exception as e:
            self.log_msg(f"❌ 初始化系统失败: {e}")
            import traceback
            self.log_msg(f"[DEBUG] {traceback.format_exc()}")

    def _start_radar_data_update(self):
        """启动雷达数据更新"""
        def update_radar_data():
            try:
                if hasattr(self, '_system') and hasattr(self._system, 'radar_data_client'):
                    data = self._system.radar_data_client.get_last_data()
                    if data:
                        self.update_radar_data(data)
            except Exception as e:
                self.log_msg(f"❌ 雷达数据更新失败: {e}")
            # 每1秒更新一次
            self.after(1000, update_radar_data)

        # 开始更新
        update_radar_data()

    def reflect_identity_choice_from_voice(self, identity_id):
        """由 IntegratedVoiceAssistant 口头切换身份时回调：只更新界面，避免再次 switch_identity。"""
        identity_names = {
            "nanny": "智能保姆",
            "mother": "母亲",
            "father": "父亲",
        }
        self.current_identity = identity_id
        self.log_msg(f"[语音] 界面已同步为「{identity_names.get(identity_id, identity_id)}」身份")
        for id, btn in self.identity_buttons.items():
            if id == identity_id:
                btn.configure(fg_color=PRIMARY_COLOR, text_color=MAIN_TEXT, border_width=1)
            else:
                btn.configure(fg_color="transparent", text_color=SECONDARY_TEXT, border_width=1)

    def _switch_identity(self, identity_id):
        identity_names = {
            "nanny": "智能保姆",
            "mother": "母亲",
            "father": "父亲",
        }
        self.current_identity = identity_id
        self.log_msg(f"[UI] 切换到 {identity_names.get(identity_id, identity_id)} 身份")

        for id, btn in self.identity_buttons.items():
            if id == identity_id:
                btn.configure(fg_color=PRIMARY_COLOR, text_color=MAIN_TEXT, border_width=1)
            else:
                btn.configure(fg_color="transparent", text_color=SECONDARY_TEXT, border_width=1)

        if hasattr(self, "_system") and self._system is not None:
            self._system.set_voice_identity(identity_id)
            if self._system.voice_assistant:
                self.log_msg(f"[UI] 语音助手已切换到 {identity_names.get(identity_id)} 身份")
            else:
                self.log_msg(
                    f"[UI] 状态播报音色已切换到 {identity_names.get(identity_id, identity_id)}，"
                    "语音助手稍后启动也会沿用该身份"
                )
        else:
            self.log_msg(f"[UI] 语音助手未初始化，稍后启动将使用 {identity_names.get(identity_id, identity_id)} 身份")
