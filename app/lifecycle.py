from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from pathlib import Path

from agents.voice_agent import IntegratedVoiceAssistant
from app.container import BabyAgentContainer
from config.settings import LANGGRAPH_INPUT_CHANNEL
from contracts import VisionDetectionEvent
from core.script_runtime_config import configured_device_index, music_local_root, music_manifest_path

PRIMARY_COLOR = "#F8C8DC"
ACCENT_COLOR = "#FFF3BF"


class BabyAgentSystem:
    def __init__(self, container: BabyAgentContainer):
        self.container = container
        self.ui_app = container.ui_app
        self.project_root = container.project_root
        self.config_path = str(container.config_path)
        self.config = container.config_data
        self.redis_client = container.redis_client
        self.video_agent = container.video_agent
        self.voice_agent = container.voice_agent
        self.notification_agent = container.notification_agent
        self.orchestrator = container.orchestrator
        self.api_services = container.api_services
        self.device_binding_state = container.device_binding_state
        self.device_lifecycle = container.device_lifecycle
        self.voice_profile_service = container.voice_profile_service
        self.hdmi_audio_keepalive = container.hdmi_audio_keepalive
        self.vision_api_client = self.api_services.vision_api_client
        self.radar_data_client = self.api_services.radar_data_client
        self.radar_enabled = self.api_services.radar_enabled
        self.voice_assistant = None
        self._voice_assistant_lock = threading.Lock()
        self._voice_assistant_starting = False
        self._voice_assistant_started = False
        self._voice_assistant_stop_requested = False
        self.music_voice_thread = None
        self._music_voice_stop = None
        self._direct_music_controller = None
        self._started = False
        self._stopped = False

        self.container.danger_callback.set_target(self._on_danger_detected)
        self.voice_agent.set_user_audio_interrupt_callback(self._interrupt_direct_user_audio)
    def _load_system_config(self):
        try:
            with open(self.config_path, "r", encoding="utf-8") as f:
                config = json.load(f)
            return self.voice_profile_service.apply_to_config(config)
        except Exception as e:
            self.ui_app.log_msg(f"读取系统配置失败，将使用默认接口地址: {e}")
            return {}

    def _on_danger_detected(self, danger_info):
        """视觉API检测到状态后，统一交给 LangGraph 决策。"""
        category = danger_info.get("category", "")
        description = danger_info.get("description", "")
        self.ui_app.log_msg(f"[状态检测] 检测到 [{category}]: {description}")
        event = VisionDetectionEvent(
            category=category,
            description=description,
            timestamp=danger_info.get("detected_at", time.time()),
            source="vision_api",
            image_url=danger_info.get("image_url", ""),
            video_url=danger_info.get("video_url", ""),
        ).to_dict()
        self.redis_client.publish(LANGGRAPH_INPUT_CHANNEL, event)
        self.ui_app.log_msg("[状态检测] 已交给 LangGraph 统一决策")

    def _setup_agent_subscriptions(self):
        self.container.bind_redis_subscriptions()

    def _start_agent_threads(self):
        self.voice_agent.start_thread()
        self.video_agent.start_thread()
        # 视觉分析列表不依赖语音助手，系统启动后即可轮询刷新UI
        self.api_services.start_monitors()
        if self.music_unifies_voice_assistant():
            self.ui_app.log_msg(
                "[语音一体化] 已合并音乐点播与助手：点播/闲聊请通过「▶ 开始监控」麦克风；待机免唤醒请设 music.require_wake_word=false。"
            )
        elif self._should_auto_start_music_voice_control():
            self.start_music_voice_control()

    def music_unifies_voice_assistant(self) -> bool:
        """是否与「开始监控」语音助手共用同一路麦克风，不并行启动音乐听写线程。"""
        try:
            with open(self.config_path, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            return bool(cfg.get("music", {}).get("unified_with_voice_assistant", True))
        except Exception:
            return True

    def _should_auto_start_music_voice_control(self) -> bool:
        if self.music_unifies_voice_assistant():
            return False
        try:
            with open(self.config_path, "r", encoding="utf-8") as f:
                config = json.load(f)
            return bool(config.get("music", {}).get("auto_start_voice_control", True))
        except Exception as e:
            self.ui_app.log_msg(f"读取音乐语音自动启动配置失败，默认自动启动: {e}")
            return True

    def _notify_ui_identity_from_verbal_voice(self, identity_id: str):
        """语音里切换身份时，反向同步界面按钮。"""
        try:
            self.voice_agent.set_output_identity(identity_id)
        except Exception:
            pass
        try:
            self.ui_app.after(0, lambda i=identity_id: self.ui_app.reflect_identity_choice_from_voice(i))
        except Exception:
            pass

    def set_voice_identity(self, identity_id: str):
        """同步 UI 身份到对话助手和被动状态播报 TTS。"""
        self.voice_agent.set_output_identity(identity_id)
        if self.voice_assistant:
            self.voice_assistant.switch_identity(identity_id)
        return True

    def get_identity_voice_settings(self, *, refresh: bool = True):
        """返回远端音色目录与本地角色映射，不执行 UI 操作。"""
        return self.voice_profile_service.snapshot(refresh=refresh).as_dict()

    def save_identity_voice_settings(self, updates):
        """保存用户角色音色映射，并热更新两套 TTS 使用者。"""
        mappings = self.voice_profile_service.save_mappings(updates)
        self.voice_agent.set_identity_voice_map(mappings)
        if self.voice_assistant:
            self.voice_assistant.set_identity_voice_map(mappings)
        current_identity = getattr(self.ui_app, "current_identity", "nanny")
        self.voice_agent.set_output_identity(current_identity)
        self.ui_app.log_msg(f"[音色设置] 已保存并热更新: {updates}")
        return self.voice_profile_service.snapshot(refresh=False).as_dict()

    def start_voice_assistant(self):
        assistant = None
        with self._voice_assistant_lock:
            if self._voice_assistant_starting:
                self.ui_app.log_msg("语音助手正在启动中，跳过重复启动请求")
                return False
            if self.voice_assistant and self._voice_assistant_started:
                self.ui_app.log_msg("语音助手已在运行，跳过重复启动")
                return True
            self._voice_assistant_starting = True
            self._voice_assistant_stop_requested = False

        try:
            if self.is_music_voice_control_running() and not self.music_unifies_voice_assistant():
                self.ui_app.log_msg("音乐语音控制正在高优先级监听，跳过普通语音助手以避免麦克风冲突")
                with self._voice_assistant_lock:
                    self._voice_assistant_starting = False
                return False

            self.ui_app.log_msg("正在启动语音服务 (PvRecorder/WASAPI)...")
            import os
            self.ui_app.log_msg(f"[DEBUG] 加载配置文件: {self.config_path}")
            self.ui_app.log_msg(f"[DEBUG] 配置文件存在: {os.path.exists(self.config_path)}")

            assistant = IntegratedVoiceAssistant(
                config_path=self.config_path,
                log_callback=self.ui_app.log_msg,
                status_callback=self.ui_app.update_status_ui,
                command_callback=self.handle_direct_music_command,
                identity_resolver=lambda: getattr(self.ui_app, "current_identity", None),
                music_duck_hooks=(
                    self.voice_agent.duck_scene_audio_for_recognition,
                    self.voice_agent.restore_scene_audio_after_recognition,
                ),
                identity_switch_notify=lambda i: self._notify_ui_identity_from_verbal_voice(i),
                user_task_hooks=(
                    self.voice_agent.begin_user_task,
                    self.voice_agent.end_user_task,
                ),
            )
            assistant.set_identity_voice_map(
                self.voice_profile_service.effective_mappings()
            )

            ui_id = self.ui_app.current_identity
            if ui_id not in assistant.identities:
                ui_id = assistant.current_identity_id
            if ui_id != assistant.current_identity_id:
                assistant.switch_identity(ui_id)

            abort_start = False
            with self._voice_assistant_lock:
                if self._voice_assistant_stop_requested:
                    self._voice_assistant_starting = False
                    self._voice_assistant_started = False
                    abort_start = True
            if abort_start:
                assistant.stop()
                return False

            self.voice_assistant = assistant
            self.voice_agent.tts_provider = assistant

            self.ui_app.log_msg("启动语音监听线程...")
            assistant.start_thread()

            self.api_services.start_monitors(announce=True)

            threading.Thread(
                target=self._diagnose_voice_services,
                args=(assistant,),
                daemon=True,
                name="VoiceServiceDiagnosticsThread",
            ).start()

            with self._voice_assistant_lock:
                self._voice_assistant_started = True
                self._voice_assistant_starting = False

            identity_info = assistant.get_current_identity()
            self.ui_app.log_msg(f"✅ 语音助手启动成功，当前身份: {identity_info['name']}，等待唤醒词：{assistant.voice_config['wake_word']}")
            return True

        except Exception as e:
            self.ui_app.log_msg(f"❌ 语音助手启动失败: {e}")
            try:
                if assistant:
                    assistant.stop()
            except Exception:
                pass
            self.voice_assistant = None
            self.voice_agent.tts_provider = None
            with self._voice_assistant_lock:
                self._voice_assistant_started = False
                self._voice_assistant_starting = False
            return False

    def _diagnose_voice_services(self, assistant):
        try:
            assistant._test_service_connectivity()
        except Exception as e:
            self.ui_app.log_msg(f"⚠️ 服务连接测试异常: {e}")
        self._diagnose_external_services()

    def _diagnose_external_services(self):
        self.api_services.diagnose_async()

    def _get_direct_music_controller(self):
        if self._direct_music_controller is not None:
            return self._direct_music_controller

        from pathlib import Path as _Path

        from services.music import (
            CloudMusicClient,
            MusicManifest,
            SmartMusicSystem,
            VLCMusicPlayer,
            load_json,
        )

        config = load_json(_Path(self.config_path))
        music_cfg = config.get("music", {})
        project_root = _Path(self.project_root)
        manifest_path = music_manifest_path(project_root, config)
        local_root = music_local_root(project_root, config)
        cloud_client = CloudMusicClient(config)
        manifest = MusicManifest(manifest_path, local_root=local_root, cloud_client=cloud_client)
        player = VLCMusicPlayer(
            normal_volume=int(music_cfg.get("normal_volume", 70)),
            recognition_volume=int(music_cfg.get("recognition_volume", 20)),
        )
        self.ui_app.log_msg(f"[音乐直控] 当前播放器后端: {player.backend_label()}")
        _uo = music_cfg.get("unified_playlist_scene_order") or ["learn", "play", "sleep"]
        unified_order = tuple(str(x) for x in _uo)
        self._direct_music_controller = SmartMusicSystem(
            manifest,
            player,
            default_scene=music_cfg.get("default_scene", "sleep"),
            unified_scene_order=unified_order,
        )
        return self._direct_music_controller

    def _interrupt_direct_user_audio(self, reason=""):
        try:
            if self._direct_music_controller is not None:
                self._direct_music_controller.player.stop()
                self.ui_app.log_msg(f"[音频仲裁] 已因高优先级状态中断主动音乐: {reason}")
        except Exception as e:
            self.ui_app.log_msg(f"[音频仲裁] 中断主动音乐失败: {e}")

    def handle_direct_music_command(self, text):
        if isinstance(text, dict):
            parsed_command = dict(text)
            action = parsed_command.get("action")
            if action == "unknown":
                return None
            if action == "tell_story":
                return self._tell_reviewed_story(parsed_command.get("raw", "") or "")
            return self.handle_direct_music_parsed(parsed_command)

        from services.music import parse_music_command

        command = (text or "").strip()
        if not command:
            return None

        default_scene = self.config.get("music", {}).get("default_scene", "sleep")
        parsed_command = parse_music_command(command, default_scene)

        if parsed_command.get("action") == "unknown":
            return None
        if parsed_command.get("action") == "tell_story":
            return self._tell_reviewed_story(command)
        return self.handle_direct_music_parsed(parsed_command)

    def handle_direct_music_parsed(self, parsed_command: dict):
        """被动情景音乐优先切歌；仅云端/VLC 等主动播放时挂起情景 pygame。"""
        from services.music import scene_label

        action = parsed_command.get("action")
        scene = parsed_command.get("scene", self.config.get("music", {}).get("default_scene", "sleep"))
        index = parsed_command.get("index")
        va = self.voice_agent

        self.ui_app.log_msg(f"[音乐直控] action={action} scene={scene}")

        def _music_system():
            return self._get_direct_music_controller()

        if action == "stop":
            va.release_scene_audio_priority()
            va.stop_scene_audio()
            if self._direct_music_controller is not None:
                self._direct_music_controller.player.stop()
            return "已停止播放音乐"

        if action == "pause":
            if va.scene_audio_suspended_by_active and self._direct_music_controller:
                self._direct_music_controller.pause()
                return "已暂停音乐"
            ok, msg = va.control_passive_music("pause")
            return msg if ok else (msg or "暂停失败")

        if action == "resume":
            if va.scene_audio_suspended_by_active and self._direct_music_controller:
                self._direct_music_controller.resume()
                return "继续播放音乐"
            ok, msg = va.control_passive_music("resume")
            return msg if ok else (msg or "继续播放失败")

        if action == "next":
            if va.scene_audio_suspended_by_active and self._direct_music_controller:
                return "已切换下一首" if _music_system().next_track() else "没有找到可播放的下一首音乐"
            ok, msg = va.control_passive_music("next")
            return msg if ok else (msg or "下一首失败")

        if action == "previous":
            if va.scene_audio_suspended_by_active and self._direct_music_controller:
                return "已切换上一首" if _music_system().previous_track() else "没有找到可播放的上一首音乐"
            ok, msg = va.control_passive_music("previous")
            return msg if ok else (msg or "上一首失败")

        if action == "open_cloud":
            return "已打开云端音乐页面" if _music_system().open_cloud_scene(scene, index) else "没有找到可打开的云端音乐页面"

        if action == "play_cloud":
            va.suspend_scene_audio_for_active()
            return f"正在播放云端{scene_label(scene)}" if _music_system().play_cloud_scene(scene, index) else "云端音乐暂时不可播放"

        if action == "download_cloud":
            return f"已下载云端{scene_label(scene)}" if _music_system().download_cloud_scene(scene, index) else "云端音乐下载失败"

        if action == "upload_cloud":
            return "已上传当前本地音乐" if _music_system().upload_current_music() else "当前没有可上传的本地音乐"

        if action == "play_scene":
            ok, msg = va.play_passive_scene(scene, index)
            return msg

        return None

    def ui_music_previous(self):
        msg = self.handle_direct_music_parsed({"action": "previous"})
        if msg:
            self.ui_app.log_msg(f"[播放器] {msg}")

    def ui_music_next(self):
        msg = self.handle_direct_music_parsed({"action": "next"})
        if msg:
            self.ui_app.log_msg(f"[播放器] {msg}")

    def ui_music_pause_resume(self):
        va = self.voice_agent
        try:
            if va.scene_audio_suspended_by_active:
                ms = self._get_direct_music_controller()
                ms.player.toggle_pause()
                st = "已暂停" if ms.player.is_explicitly_paused() else "继续播放"
                self.ui_app.log_msg(f"[播放器] {st}")
                return
            if va.is_scene_audio_explicitly_paused():
                msg = self.handle_direct_music_parsed({"action": "resume"})
            else:
                msg = self.handle_direct_music_parsed({"action": "pause"})
            if msg:
                self.ui_app.log_msg(f"[播放器] {msg}")
        except Exception as e:
            self.ui_app.log_msg(f"[播放器] 暂停/播放切换失败: {e}")

    async def _tell_reviewed_story(self, command: str):
        from pathlib import Path as _Path

        from services.music import generate_safe_baby_story, load_json

        self.ui_app.log_msg("[故事生成] 正在生成婴幼儿安全故事并进行二次审核...")
        config = load_json(_Path(self.config_path))
        story = await asyncio.to_thread(
            generate_safe_baby_story,
            config,
            command,
            lambda msg: self.ui_app.log_msg(f"[故事审核] {msg}"),
        )
        return story

    def stop_voice_assistant(self):
        self.api_services.stop_monitors()

        if self.voice_assistant:
            try:
                self.voice_assistant.stop()
                self.ui_app.log_msg("语音助手已停止")
            except Exception as e:
                self.ui_app.log_msg(f"停止语音助手时出错: {e}")
            self.voice_assistant = None
            self.voice_agent.tts_provider = None
        with self._voice_assistant_lock:
            self._voice_assistant_stop_requested = True
            self._voice_assistant_started = False
            self._voice_assistant_starting = False

    def is_music_voice_control_running(self) -> bool:
        return self.music_voice_thread is not None and self.music_voice_thread.is_alive()

    def _on_music_voice_command(self, parsed: dict, raw_command: str):
        from pathlib import Path as _Path

        from services.music import generate_safe_baby_story, load_json, speak_text_with_tts

        action = parsed.get("action")
        cfg = load_json(_Path(self.config_path))

        if action == "tell_story":
            self.ui_app.log_msg("[音乐语音] 正在生成婴幼儿安全故事...")
            story = generate_safe_baby_story(cfg, raw_command or "", self.ui_app.log_msg)
            speak_text_with_tts(cfg, story, self.ui_app.log_msg)
            return

        if action == "unknown" and bool(cfg.get("music", {}).get("fallback_to_llm_chat", True)):
            utter = (raw_command or "").strip()
            music_cfg = cfg.get("music", {})
            min_len = int(music_cfg.get("llm_chat_min_text_len", 2))
            if len(utter) >= min_len:
                self.ui_app.log_msg(f"[音乐语音→聊天] {utter}")
                from core.music_thread_llm_chat import run_sync_llm_chat_reply

                run_sync_llm_chat_reply(
                    cfg,
                    utter,
                    self.ui_app.log_msg,
                    min_len=min_len,
                    identity_id=getattr(self.ui_app, "current_identity", None),
                )
            else:
                self.ui_app.log_msg("[音乐语音] 未识别的指令且话术过短，已忽略（可说完整聊天或播放控制句）")
            return

        msg = self.handle_direct_music_parsed(parsed)
        if msg:
            self.ui_app.log_msg(f"[音乐指令] {msg}")

    def start_music_voice_control(self):
        """在主进程线程中运行连续 ASR 音乐语音控制，与 VoiceAgent 情景音乐同一进程。"""
        if self.music_unifies_voice_assistant():
            self.ui_app.log_msg(
                "[音乐语音] 已与「开始监控」整包助手合并：点播/闲聊使用同一麦克风与讯飞听写链路；"
                "唤醒对话内先说唤醒词再问即可；待机免唤醒点播请把 config.json 里 music.require_wake_word 设为 false。"
            )
            try:
                if hasattr(self.ui_app, "music_voice_btn"):
                    self.ui_app.after(
                        0,
                        lambda: self.ui_app.music_voice_btn.configure(
                            text="🔗 点播已并入助手",
                            fg_color=ACCENT_COLOR,
                            hover_color="#FFEB85",
                        ),
                    )
            except Exception:
                pass
            return

        if self.is_music_voice_control_running():
            self.ui_app.log_msg("音乐语音控制已在运行")
            return

        if getattr(self, "voice_assistant", None) is not None:
            self.ui_app.log_msg(
                "[音乐语音] 「开始监控」语音助手已在运行，麦克风由其独占；已跳过独立音乐监听线程，避免与讯飞听写/PvRecorder 双路争麦卡顿。"
            )
            return

        from services.music import run_music_voice_listener

        self._music_voice_stop = threading.Event()

        def runner():
            try:
                run_music_voice_listener(
                    duck_for_recognition=self.voice_agent.duck_scene_audio_for_recognition,
                    restore_after_recognition=self.voice_agent.restore_scene_audio_after_recognition,
                    on_command=self._on_music_voice_command,
                    config_path=Path(self.config_path),
                    device_index=configured_device_index(self.config, "human_voice_command"),
                    stop_event=self._music_voice_stop,
                )
            except Exception as e:
                self.ui_app.log_msg(f"❌ 音乐语音监听异常退出: {e}")

        self.music_voice_thread = threading.Thread(
            target=runner,
            daemon=True,
            name="MusicVoiceWakeThread",
        )
        self.music_voice_thread.start()
        self.ui_app.log_msg("✅ 音乐语音已启动：连续听写(ASR)")

        def _tick_btn_started():
            if hasattr(self.ui_app, "music_voice_btn"):
                self.ui_app.music_voice_btn.configure(text="⏹ 音乐语音", fg_color=PRIMARY_COLOR)

        try:
            self.ui_app.after(0, _tick_btn_started)
        except Exception:
            pass

    def stop_music_voice_control(self):
        """请求停止并让监听线程退出（尽量 join，便于切换模式后立即重启）。"""
        if self.music_unifies_voice_assistant():
            self.ui_app.log_msg("[音乐语音] 一体化模式下无主监听线程；恢复按钮文案。")
            try:
                if hasattr(self.ui_app, "music_voice_btn"):
                    self.ui_app.after(
                        0,
                        lambda: self.ui_app.music_voice_btn.configure(
                            text="🎙️ 音乐语音",
                            fg_color=ACCENT_COLOR,
                            hover_color="#FFEB85",
                        ),
                    )
            except Exception:
                pass
            return

        if self.music_voice_thread is None:
            self.ui_app.log_msg("音乐语音控制未运行")
            return

        if self._music_voice_stop:
            self._music_voice_stop.set()

        alive = self.music_voice_thread.is_alive()
        if alive:
            self.music_voice_thread.join(timeout=4.0)
        self.music_voice_thread = None
        self._music_voice_stop = None
        self.ui_app.log_msg("音乐语音监听已停止")

        def _tick_btn_idle():
            if hasattr(self.ui_app, "music_voice_btn"):
                self.ui_app.music_voice_btn.configure(text="🎙️ 音乐语音", fg_color=ACCENT_COLOR)

        try:
            self.ui_app.after(0, _tick_btn_idle)
        except Exception:
            pass

    def start(self):
        if self._started:
            return
        self._stopped = False
        self._setup_agent_subscriptions()
        self.device_lifecycle.start()
        self.hdmi_audio_keepalive.start()
        self._start_agent_threads()
        self._started = True
        self.ui_app.log_msg("Baby Agent System: 智能婴儿监护助手 - 所有Agent和Redis客户端已初始化并启动。")

    def run(self):
        self.ui_app.mainloop()

    def stop(self):
        if self._stopped:
            return
        self._stopped = True
        try:
            if self.music_voice_thread is not None:
                self.stop_music_voice_control()
        except Exception as e:
            self.ui_app.log_msg(f"停止音乐语音监听时出错: {e}")
        try:
            self.stop_voice_assistant()
        except Exception as e:
            self.ui_app.log_msg(f"停止语音助手时出错: {e}")
        try:
            if hasattr(self.voice_agent, "stop_scene_audio"):
                self.voice_agent.stop_scene_audio()
        except Exception as e:
            self.ui_app.log_msg(f"停止场景音频时出错: {e}")
        try:
            if hasattr(self.video_agent, "cleanup"):
                self.video_agent.cleanup()
        except Exception as e:
            self.ui_app.log_msg(f"清理视频Agent时出错: {e}")
        try:
            if hasattr(self.redis_client, "stop"):
                self.redis_client.stop()
        except Exception as e:
            self.ui_app.log_msg(f"停止Redis客户端时出错: {e}")
        try:
            self.device_lifecycle.stop()
        except Exception as e:
            self.ui_app.log_msg(f"停止设备注册与心跳服务时出错: {e}")
        try:
            self.hdmi_audio_keepalive.stop()
        except Exception as e:
            self.ui_app.log_msg(f"停止HDMI音频保活时出错: {e}")


