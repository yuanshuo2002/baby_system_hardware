#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
本地音乐管理前端。

用于把用户合法拥有或可授权使用的音乐导入到配置的场景目录，
并同步维护配置的音乐清单。
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.env_loader import load_project_env
from core.script_runtime_config import load_project_config, music_local_root, music_manifest_path

load_project_env(PROJECT_ROOT)
APP_CONFIG = load_project_config(PROJECT_ROOT)
MUSIC_ROOT = music_local_root(PROJECT_ROOT, APP_CONFIG)
MANIFEST_PATH = music_manifest_path(PROJECT_ROOT, APP_CONFIG)
SCENES = {
    "sleep": "睡眠/安抚",
    "play": "玩耍/儿歌",
    "learn": "学习/故事",
}
SUPPORTED_EXTENSIONS = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg"}


def load_manifest() -> dict:
    if not MANIFEST_PATH.exists():
        return {"scenes": {scene: {"local": [], "online": []} for scene in SCENES}}

    with MANIFEST_PATH.open("r", encoding="utf-8") as f:
        data = json.load(f)

    data.setdefault("scenes", {})
    for scene in SCENES:
        data["scenes"].setdefault(scene, {"local": [], "online": []})
        data["scenes"][scene].setdefault("local", [])
        data["scenes"][scene].setdefault("online", [])
    return data


def save_manifest(data: dict) -> None:
    with MANIFEST_PATH.open("w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")


def relative_to_project(path: Path) -> str:
    return path.resolve().relative_to(PROJECT_ROOT.resolve()).as_posix()


def ensure_music_dirs() -> None:
    for scene in SCENES:
        (MUSIC_ROOT / scene).mkdir(parents=True, exist_ok=True)


class MusicManagerApp(ctk.CTk):
    def __init__(self):
        super().__init__()
        ensure_music_dirs()

        self.title("本地音乐管理")
        self.geometry("760x560")
        self.configure(fg_color="#FFF9F0")

        ctk.set_appearance_mode("Light")
        ctk.set_default_color_theme("blue")

        self.scene_var = ctk.StringVar(value="sleep")
        self.manifest = load_manifest()

        self._build_ui()
        self.refresh_list()

    def _build_ui(self) -> None:
        title = ctk.CTkLabel(
            self,
            text="本地音乐管理",
            font=("Microsoft YaHei", 24, "bold"),
            text_color="#5A5A5A",
        )
        title.pack(anchor="w", padx=24, pady=(20, 8))

        notice = ctk.CTkLabel(
            self,
            text=f"仅导入你拥有版权、已购买或获得授权的音乐文件。导入后会复制到 {MUSIC_ROOT.name}/ 对应场景目录。",
            font=("Microsoft YaHei", 12),
            text_color="#948A75",
            wraplength=700,
            justify="left",
        )
        notice.pack(anchor="w", padx=24, pady=(0, 14))

        toolbar = ctk.CTkFrame(self, fg_color="transparent")
        toolbar.pack(fill="x", padx=24, pady=(0, 12))

        ctk.CTkLabel(toolbar, text="场景：", font=("Microsoft YaHei", 13, "bold")).pack(side="left")
        scene_menu = ctk.CTkOptionMenu(
            toolbar,
            values=[f"{scene} - {label}" for scene, label in SCENES.items()],
            command=self.on_scene_changed,
            width=180,
        )
        scene_menu.set("sleep - 睡眠/安抚")
        scene_menu.pack(side="left", padx=(8, 12))

        ctk.CTkButton(toolbar, text="导入本地音乐", command=self.import_music).pack(side="left", padx=6)
        ctk.CTkButton(toolbar, text="扫描目录并更新清单", command=self.scan_scene_dirs).pack(side="left", padx=6)
        ctk.CTkButton(toolbar, text="打开音乐目录", command=self.open_music_dir).pack(side="left", padx=6)

        self.list_frame = ctk.CTkScrollableFrame(
            self,
            fg_color="#FFFFFF",
            corner_radius=12,
            border_width=1,
            border_color="#D9E9E7",
        )
        self.list_frame.pack(fill="both", expand=True, padx=24, pady=(0, 16))

        self.status_label = ctk.CTkLabel(
            self,
            text="",
            font=("Microsoft YaHei", 12),
            text_color="#948A75",
        )
        self.status_label.pack(anchor="w", padx=24, pady=(0, 14))

    def on_scene_changed(self, value: str) -> None:
        self.scene_var.set(value.split(" - ", 1)[0])
        self.refresh_list()

    def current_scene(self) -> str:
        return self.scene_var.get()

    def import_music(self) -> None:
        scene = self.current_scene()
        files = filedialog.askopenfilenames(
            title="选择要导入的音乐文件",
            filetypes=[
                ("音频文件", "*.mp3 *.wav *.m4a *.aac *.flac *.ogg"),
                ("所有文件", "*.*"),
            ],
        )
        if not files:
            return

        imported = 0
        skipped = 0
        target_dir = MUSIC_ROOT / scene
        target_dir.mkdir(parents=True, exist_ok=True)

        for raw_file in files:
            source = Path(raw_file)
            if source.suffix.lower() not in SUPPORTED_EXTENSIONS:
                skipped += 1
                continue

            target = self._unique_target_path(target_dir / source.name)
            shutil.copy2(source, target)
            self._add_local_to_manifest(scene, target)
            imported += 1

        save_manifest(self.manifest)
        self.refresh_list()
        messagebox.showinfo("导入完成", f"已导入 {imported} 个文件，跳过 {skipped} 个不支持的文件。")

    def scan_scene_dirs(self) -> None:
        added = 0
        for scene in SCENES:
            scene_dir = MUSIC_ROOT / scene
            scene_dir.mkdir(parents=True, exist_ok=True)
            for path in sorted(scene_dir.iterdir()):
                if path.is_file() and path.suffix.lower() in SUPPORTED_EXTENSIONS:
                    if self._add_local_to_manifest(scene, path):
                        added += 1

        save_manifest(self.manifest)
        self.refresh_list()
        messagebox.showinfo("扫描完成", f"已同步 {added} 个新增文件到 {MANIFEST_PATH.name}。")

    def open_music_dir(self) -> None:
        import os
        import subprocess
        import sys

        scene_dir = MUSIC_ROOT / self.current_scene()
        scene_dir.mkdir(parents=True, exist_ok=True)
        if sys.platform.startswith("win"):
            os.startfile(scene_dir)
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(scene_dir)])
        else:
            subprocess.Popen(["xdg-open", str(scene_dir)])

    def refresh_list(self) -> None:
        for widget in self.list_frame.winfo_children():
            widget.destroy()

        scene = self.current_scene()
        local_items = self.manifest["scenes"].get(scene, {}).get("local", [])

        if not local_items:
            ctk.CTkLabel(
                self.list_frame,
                text="当前场景暂无本地音乐。可点击“导入本地音乐”，或直接复制到对应目录后点击扫描。",
                font=("Microsoft YaHei", 13),
                text_color="#948A75",
                wraplength=660,
            ).pack(anchor="w", padx=16, pady=16)
        else:
            for item in local_items:
                self._create_music_row(scene, item)

        self.status_label.configure(
            text=f"当前场景：{scene} - {SCENES[scene]}，本地音乐 {len(local_items)} 首。"
        )

    def _create_music_row(self, scene: str, item: str) -> None:
        row = ctk.CTkFrame(self.list_frame, fg_color="#FFF9F0", corner_radius=8)
        row.pack(fill="x", padx=10, pady=6)

        exists = (PROJECT_ROOT / item).exists()
        text_color = "#5A5A5A" if exists else "#D32F2F"
        status = "" if exists else "（文件不存在）"

        ctk.CTkLabel(
            row,
            text=f"{item} {status}",
            font=("Microsoft YaHei", 12),
            text_color=text_color,
            anchor="w",
        ).pack(side="left", fill="x", expand=True, padx=12, pady=10)

        ctk.CTkButton(
            row,
            text="从清单移除",
            width=100,
            fg_color="#FFCDD2",
            hover_color="#EF9A9A",
            text_color="#5A5A5A",
            command=lambda: self.remove_from_manifest(scene, item),
        ).pack(side="right", padx=10, pady=8)

    def remove_from_manifest(self, scene: str, item: str) -> None:
        local_items = self.manifest["scenes"][scene]["local"]
        if item in local_items:
            local_items.remove(item)
            save_manifest(self.manifest)
        self.refresh_list()

    def _add_local_to_manifest(self, scene: str, path: Path) -> bool:
        rel_path = relative_to_project(path)
        local_items = self.manifest["scenes"][scene]["local"]
        if rel_path not in local_items:
            local_items.append(rel_path)
            return True
        return False

    @staticmethod
    def _unique_target_path(path: Path) -> Path:
        if not path.exists():
            return path

        stem = path.stem
        suffix = path.suffix
        parent = path.parent
        idx = 1
        while True:
            candidate = parent / f"{stem}_{idx}{suffix}"
            if not candidate.exists():
                return candidate
            idx += 1


if __name__ == "__main__":
    app = MusicManagerApp()
    app.mainloop()
