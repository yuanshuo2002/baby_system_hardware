import customtkinter as ctk
import threading
import asyncio
import time
import os
import json
from pathlib import Path
import sys
import requests

from agents.ui_agent import SmartCribApp
from agents.video_agent import VideoAgent
from agents.voice_agent import VoiceAgent, IntegratedVoiceAssistant
from agents.notification_agent import NotificationAgent
from core.langgraph_orchestrator import LangGraphOrchestrator
from core.redis_client import RedisClient
from core.vision_api_client import VisionAPIClient
from core.radar_data_client import RadarDataClient
from config.settings import REDIS_HOST, REDIS_PORT, REDIS_DB, VIDEO_ANOMALY_CHANNEL, LANGGRAPH_INPUT_CHANNEL, SOOTHING_COMMANDS_CHANNEL, NOTIFICATION_COMMANDS_CHANNEL

PRIMARY_COLOR = "#F8C8DC"
SECONDARY_COLOR = "#C1E7E3"
ACCENT_COLOR = "#FFF3BF"
MAIN_TEXT = "#5A5A5A"
SECONDARY_TEXT = "#948A75"


def _load_project_dotenv() -> None:
    """从项目根目录 .env 读取 KEY=VALUE（不覆盖已存在的环境变量），便于 IFLYTEK_* 等密钥生效。"""
    env_path = Path(__file__).resolve().parent / ".env"
    if not env_path.is_file():
        return
    try:
        text = env_path.read_text(encoding="utf-8")
        if text.startswith("\ufeff"):
            text = text[1:]
        for raw in text.splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if "=" not in line:
                continue
            key, _, val = line.partition("=")
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = val
    except OSError:
        pass


class BabyAgentSystem:
    def __init__(self, ui_app: SmartCribApp):
        self.ui_app = ui_app
        self.redis_client = RedisClient(host=REDIS_HOST, port=REDIS_PORT, db=REDIS_DB)
        self.ui_app.redis_client = self.redis_client

        self.config_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")
        self.config = self._load_system_config()
        vision_cfg = self.config.get("vision_api", {})
        radar_cfg = self.config.get("radar", {})
        if hasattr(self.ui_app, "apply_video_config"):
            self.ui_app.apply_video_config(vision_cfg)

        self.video_agent = VideoAgent(
            self.redis_client,
            ui_app.log_msg,
            vision_config=vision_cfg,
        )

        self.voice_assistant = None
        self._voice_assistant_lock = threading.Lock()
        self._voice_assistant_starting = False
        self._voice_assistant_started = False
        self._voice_assistant_stop_requested = False
        self.voice_agent = VoiceAgent(
            self.redis_client,
            ui_app.log_msg,
            tts_provider=None,
            config_path=self.config_path,
        )
        self.voice_agent.set_output_identity(getattr(ui_app, "current_identity", "nanny"))
        self.voice_agent.set_user_audio_interrupt_callback(self._interrupt_direct_user_audio)

        self.notification_agent = NotificationAgent(self.redis_client, ui_app.log_msg)
        self.orchestrator = LangGraphOrchestrator(self.redis_client, ui_app.log_msg)
        self.music_voice_thread = None
        self._music_voice_stop = None
        self._direct_music_controller = None
        self.music_use_porcupine_wake = bool(self.config.get("music", {}).get("use_porcupine_wake", True))

        # 初始化视觉API客户端
        self.vision_api_client = VisionAPIClient(
            api_url=os.getenv("BABY_VISION_LIST_URL", vision_cfg.get("list_url", "http://223.247.96.246:30006/api/faceunderstand/list")),
            log_callback=ui_app.log_msg,
            ui_update_callback=ui_app.update_vision_data
        )
        self.vision_api_client.set_danger_callback(self._on_danger_detected)
        self.vision_api_client.set_check_interval(5)  # 每5秒检查一次

        # 初始化毫米波雷达数据客户端
        self.radar_data_client = RadarDataClient(
            api_url=os.getenv("BABY_RADAR_API_URL", radar_cfg.get("api_url", "http://223.247.96.246:30006/api/r60abd1/get_by_deviceid/R60ABD1")),
            log_callback=ui_app.log_msg,
            data_callback=ui_app.update_radar_data
        )
        self.radar_enabled = bool(radar_cfg.get("enabled", True))

        self._setup_agent_subscriptions()
        self._start_agent_threads()

    def _load_system_config(self):
        try:
            with open(self.config_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            self.ui_app.log_msg(f"读取系统配置失败，将使用默认接口地址: {e}")
            return {}

    def _on_danger_detected(self, danger_info):
        """视觉API检测到状态后，统一交给 LangGraph 决策。"""
        category = danger_info.get("category", "")
        description = danger_info.get("description", "")
        self.ui_app.log_msg(f"[状态检测] 检测到 [{category}]: {description}")
        event = {
            "category": category,
            "description": description,
            "timestamp": danger_info.get("detected_at", time.time()),
            "source": "vision_api",
            "image_url": danger_info.get("image_url", ""),
            "video_url": danger_info.get("video_url", ""),
        }
        self.redis_client.publish(LANGGRAPH_INPUT_CHANNEL, event)
        self.ui_app.log_msg("[状态检测] 已交给 LangGraph 统一决策")

    def _publish_audio_cry_event(self, event):
        event = dict(event or {})
        event.setdefault("event", "baby_crying_audio")
        event.setdefault("state_id", "crying")
        event.setdefault("category", "哭闹")
        event.setdefault("source", "audio_cry_detector")
        event.setdefault("stable_confirmed", True)
        event.setdefault("force_dispatch", True)
        event.setdefault("timestamp", time.time())
        self.ui_app.log_msg(
            f"[哭声监听] 检测到婴儿哭声，confidence={event.get('confidence', 'n/a')}，已交给 LangGraph"
        )
        self.redis_client.publish(LANGGRAPH_INPUT_CHANNEL, event)

    def ensure_audio_cry_monitor(self):
        assistant = getattr(self, "voice_assistant", None)
        if not assistant:
            self.ui_app.log_msg("[哭声监听] 语音助手未启动，无法单独开启哭声监听")
            return False
        ok = bool(assistant.ensure_audio_cry_monitor())
        if ok:
            self.ui_app.log_msg("[哭声监听] 已确认后台监听任务")
        return ok

    def _setup_agent_subscriptions(self):
        self.redis_client.subscribe(VIDEO_ANOMALY_CHANNEL, self.video_agent.handle_anomaly_event)
        self.redis_client.subscribe(LANGGRAPH_INPUT_CHANNEL, self.orchestrator.handle_input_event)
        self.redis_client.subscribe(SOOTHING_COMMANDS_CHANNEL, self.voice_agent.handle_soothing_command)
        self.redis_client.subscribe(NOTIFICATION_COMMANDS_CHANNEL, self.notification_agent.handle_notification_command)

    def _start_agent_threads(self):
        self.voice_agent.start_thread()
        self.video_agent.start_thread()
        # 视觉分析列表不依赖语音助手，系统启动后即可轮询刷新UI
        if not self.vision_api_client.is_running():
            self.vision_api_client.start()
        # 启动毫米波雷达数据客户端
        if self.radar_enabled and not self.radar_data_client.is_running():
            self.radar_data_client.start()
        elif not self.radar_enabled:
            self.ui_app.log_msg("毫米波雷达数据获取已在配置中关闭")
        if self.music_unifies_voice_assistant():
            self.ui_app.log_msg(
                "[语音一体化] 已合并音乐点播与助手：点播/闲聊请通过「▶ 开始监控」麦克风；待机免唤醒请设 music.require_wake_word=false。"
            )
        elif self._should_auto_start_music_voice_control():
            self.start_music_voice_control()

    def music_unifies_voice_assistant(self) -> bool:
        """是否与「开始监控」语音助手共用同一路麦克风，不并行启动 Porcupine/连续听写音乐线程。"""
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
                cry_event_callback=self._publish_audio_cry_event,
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

            # 启动视觉API监控
            if not self.vision_api_client.is_running():
                self.ui_app.log_msg("启动视觉API监控...")
                self.vision_api_client.start()
                self.ui_app.log_msg("✅ 视觉API监控已启动")

            # 启动毫米波雷达数据获取
            if self.radar_enabled and not self.radar_data_client.is_running():
                self.ui_app.log_msg("启动毫米波雷达数据获取...")
                self.radar_data_client.start()
                self.ui_app.log_msg("✅ 毫米波雷达数据获取已启动")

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
        checks = []
        vision_cfg = self.config.get("vision_api", {})
        radar_cfg = self.config.get("radar", {})
        checks.append(("视觉列表", "GET", os.getenv("BABY_VISION_LIST_URL", vision_cfg.get("list_url", "")), None))
        checks.append(("雷达数据", "GET", os.getenv("BABY_RADAR_API_URL", radar_cfg.get("api_url", "")), None))
        tts_url = os.getenv("BABY_TTS_API_URL", "").strip() or self.config.get("tts", {}).get("api_url", "")
        checks.append(("TTS", "POST", tts_url, {
            "input": "服务测试",
            "voice": "001",
            "response_format": "wav",
            "sample_rate": int(self.config.get("tts", {}).get("sample_rate", 24000)),
        }))
        checks.append(("LLM", "POST", self.config.get("llm", {}).get("api_url", ""), {
            "model": self.config.get("llm", {}).get("model", "qwen2.5-instruct"),
            "messages": [{"role": "user", "content": "你好"}],
            "stream": False,
        }))

        def run():
            for name, method, url, payload in checks:
                if not url:
                    self.ui_app.log_msg(f"[服务诊断] {name}: 未配置URL")
                    continue
                try:
                    if method == "POST":
                        resp = requests.post(url, json=payload, timeout=5)
                    else:
                        resp = requests.get(url, timeout=5)
                    if resp.status_code == 200:
                        self.ui_app.log_msg(f"[服务诊断] {name}: ✅ HTTP 200")
                    else:
                        self.ui_app.log_msg(f"[服务诊断] {name}: ❌ HTTP {resp.status_code}")
                except requests.RequestException as e:
                    self.ui_app.log_msg(f"[服务诊断] {name}: ❌ 请求失败 {e}")

        threading.Thread(target=run, daemon=True, name="ServiceDiagnosticsThread").start()

    def _get_direct_music_controller(self):
        if self._direct_music_controller is not None:
            return self._direct_music_controller

        project_root = os.path.dirname(os.path.abspath(__file__))
        from pathlib import Path as _Path

        from scripts.human_voice_command import (
            CloudMusicClient,
            MusicManifest,
            SmartMusicSystem,
            VLCMusicPlayer,
            load_json,
        )

        config = load_json(_Path(self.config_path))
        music_cfg = config.get("music", {})
        manifest_path = _Path(project_root) / music_cfg.get("manifest_path", "music_manifest.json")
        local_root = _Path(project_root) / music_cfg.get("local_root", "music")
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

    def handle_direct_music_command(self, text: str):
        from scripts.human_voice_command import parse_music_command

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
        from scripts.human_voice_command import scene_label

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

        from scripts.human_voice_command import generate_safe_baby_story, load_json

        self.ui_app.log_msg("[故事生成] 正在生成婴幼儿安全故事并进行二次审核...")
        config_path = _Path(os.path.dirname(os.path.abspath(__file__))) / "config.json"
        config = load_json(config_path)
        story = await asyncio.to_thread(
            generate_safe_baby_story,
            config,
            command,
            lambda msg: self.ui_app.log_msg(f"[故事审核] {msg}"),
        )
        return story

    def stop_voice_assistant(self):
        # 停止视觉API监控
        if self.vision_api_client.is_running():
            self.vision_api_client.stop()
            self.ui_app.log_msg("视觉API监控已停止")

        # 停止毫米波雷达数据获取
        if self.radar_data_client.is_running():
            self.radar_data_client.stop()
            self.ui_app.log_msg("毫米波雷达数据获取已停止")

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

    def set_music_use_porcupine_wake(self, enabled: bool, persist: bool = True) -> None:
        """是否使用 Porcupine 做音乐监听唤醒：关则用连续麦克风听写(ASR)。"""

        self.music_use_porcupine_wake = bool(enabled)
        self.config.setdefault("music", {})["use_porcupine_wake"] = self.music_use_porcupine_wake
        if persist:
            try:
                with open(self.config_path, "r", encoding="utf-8") as f:
                    cfg = json.load(f)
                cfg.setdefault("music", {})["use_porcupine_wake"] = self.music_use_porcupine_wake
                with open(self.config_path, "w", encoding="utf-8") as f:
                    json.dump(cfg, f, ensure_ascii=False, indent=2)
                    f.write("\n")
            except Exception as e:
                self.ui_app.log_msg(f"保存 music.use_porcupine_wake 失败: {e}")

    def restart_music_voice_if_running_after_mode_change(self) -> None:
        """切换 Porcupine/连续听写后，若在运行则先停再起，使新模式生效。"""
        if not self.is_music_voice_control_running():
            return
        self.stop_music_voice_control()
        self.ui_app.after(650, lambda: self.start_music_voice_control())

    def _on_music_voice_command(self, parsed: dict, raw_command: str):
        from pathlib import Path as _Path

        from scripts.human_voice_command import generate_safe_baby_story, load_json, speak_text_with_tts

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
        """在主进程线程中运行 Porcupine 唤醒 + ASR，与 VoiceAgent 情景音乐同一进程。"""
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

        from scripts.human_voice_command import run_music_voice_listener

        self._music_voice_stop = threading.Event()

        def runner():
            try:
                run_music_voice_listener(
                    duck_for_recognition=self.voice_agent.duck_scene_audio_for_recognition,
                    restore_after_recognition=self.voice_agent.restore_scene_audio_after_recognition,
                    on_command=self._on_music_voice_command,
                    config_path=Path(self.config_path),
                    device_index=-1,
                    stop_event=self._music_voice_stop,
                    use_porcupine_wake=self.music_use_porcupine_wake,
                )
            except Exception as e:
                self.ui_app.log_msg(f"❌ 音乐语音监听异常退出: {e}")

        self.music_voice_thread = threading.Thread(
            target=runner,
            daemon=True,
            name="MusicVoiceWakeThread",
        )
        self.music_voice_thread.start()
        mode = "Porcupine 唤醒" if self.music_use_porcupine_wake else "连续听写(ASR)，无 Porcupine"
        self.ui_app.log_msg(f"✅ 音乐语音已启动：{mode}")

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
        self.ui_app.log_msg("Baby Agent System: 智能婴儿监护助手 - 所有Agent和Redis客户端已初始化并启动。")
        self.ui_app.mainloop()


if __name__ == "__main__":
    _load_project_dotenv()
    app = SmartCribApp()

    redis_client = getattr(app, "redis_client", None)
    if redis_client and redis_client.is_using_in_memory():
        app.log_msg("⚠️ Redis 未启动，当前使用本地内存消息模式运行")
    elif redis_client:
        app.log_msg("✅ Redis 连接成功！")

    app.mainloop()
