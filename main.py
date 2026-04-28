import customtkinter as ctk
import threading
import asyncio
import time
import os
import json
import subprocess
import sys
from typing import Optional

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


class BabyAgentSystem:
    def __init__(self, ui_app: SmartCribApp):
        self.ui_app = ui_app
        self.redis_client = RedisClient(host=REDIS_HOST, port=REDIS_PORT, db=REDIS_DB)
        self.ui_app.redis_client = self.redis_client

        self.video_agent = VideoAgent(self.redis_client, ui_app.log_msg)

        self.voice_assistant = None
        self.voice_agent = VoiceAgent(self.redis_client, ui_app.log_msg, tts_provider=None)

        self.notification_agent = NotificationAgent(self.redis_client, ui_app.log_msg)
        self.orchestrator = LangGraphOrchestrator(self.redis_client, ui_app.log_msg)
        self.music_voice_process = None
        self._direct_music_controller = None
        
        # 防抖动机制：记录上次语音播报的时间
        self._last_alert_time = 0
        self._alert_cooldown = 15  # 冷却时间（秒）

        # 初始化视觉API客户端
        self.vision_api_client = VisionAPIClient(
            log_callback=ui_app.log_msg,
            ui_update_callback=ui_app.update_vision_data
        )
        self.vision_api_client.set_danger_callback(self._on_danger_detected)
        self.vision_api_client.set_check_interval(5)  # 每5秒检查一次

        # 初始化毫米波雷达数据客户端
        self.radar_data_client = RadarDataClient(
            api_url="http://223.247.96.246:30006/api/r60abd1/get_by_deviceid/R60ABD1",
            log_callback=ui_app.log_msg,
            data_callback=ui_app.update_radar_data
        )

        self._setup_agent_subscriptions()
        self._start_agent_threads()

    def _on_danger_detected(self, danger_info):
        """当视觉API检测到状态时调用"""
        category = danger_info.get("category", "")
        description = danger_info.get("description", "")
        self.ui_app.log_msg(f"[状态检测] 检测到 [{category}]: {description}")

        # 如果语音助手已启动，根据类别给出不同的语音提醒
        if self.voice_assistant and self.voice_assistant.running_flag:
            # 防抖动检查
            current_time = time.time()
            time_since_last_alert = current_time - self._last_alert_time
            
            if time_since_last_alert < self._alert_cooldown:
                self.ui_app.log_msg(f"[防抖动] 距离上次提醒仅 {time_since_last_alert:.1f} 秒，跳过本次语音播报")
                return
            
            # 构建询问语句
            alert_message = self._generate_alert_by_category(category, description)
            if alert_message:
                self.ui_app.log_msg(f"[主动提醒] {alert_message}")
                # 更新上次提醒时间
                self._last_alert_time = current_time

                # 在后台线程中执行语音播报
                threading.Thread(
                    target=self._speak_danger_alert,
                    args=(alert_message,),
                    daemon=True
                ).start()

    def _generate_alert_by_category(self, category: str, description: str) -> Optional[str]:
        """根据类别生成不同的语音提醒，只有指定类别才会播报"""
        alerts = {
            "熟睡": None,  # 不需要提醒
            "侧睡趴睡": "宝宝现在是侧睡或趴睡，注意呼吸安全哦。",
            "刚睡醒": None,  # 不需要提醒
            "坐起": None,  # 不需要提醒
            "翻身": None,  # 不需要提醒
            "站立": None,  # 不需要提醒
            "高兴玩耍": None,  # 不需要提醒
            "哭闹": "宝宝好像在哭，需要我安抚一下吗？",
            "危险动作": "检测到危险动作，请注意宝宝安全！"
        }
        return alerts.get(category)

    def _speak_danger_alert(self, message: str):
        """在后台线程中播放危险提醒"""
        try:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)

            async def speak():
                # 先播放提醒
                await self.voice_assistant.speak_async(message)
                # 然后等待用户回应（进入对话模式）
                self.voice_assistant.in_conversation = True

            loop.run_until_complete(speak())
            loop.close()
        except Exception as e:
            self.ui_app.log_msg(f"[主动询问] 语音播报失败: {e}")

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
        if not self.radar_data_client.is_running():
            self.radar_data_client.start()
        # 启动雷达数据更新线程
        threading.Thread(target=self._radar_data_update_loop, daemon=True, name="RadarDataUpdateThread").start()
        if self._should_auto_start_music_voice_control():
            self.start_music_voice_control()

    def _should_auto_start_music_voice_control(self) -> bool:
        config_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")
        try:
            with open(config_path, "r", encoding="utf-8") as f:
                config = json.load(f)
            return bool(config.get("music", {}).get("auto_start_voice_control", True))
        except Exception as e:
            self.ui_app.log_msg(f"读取音乐语音自动启动配置失败，默认自动启动: {e}")
            return True

    def start_voice_assistant(self):
        try:
            if self.is_music_voice_control_running():
                self.ui_app.log_msg("音乐语音控制正在高优先级监听，跳过普通语音助手以避免麦克风冲突")
                return

            self.ui_app.log_msg("正在启动语音服务 (PvRecorder/WASAPI)...")
            import os
            config_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")
            self.ui_app.log_msg(f"[DEBUG] 加载配置文件: {config_path}")
            self.ui_app.log_msg(f"[DEBUG] 配置文件存在: {os.path.exists(config_path)}")
            
            self.voice_assistant = IntegratedVoiceAssistant(
                config_path=config_path,
                log_callback=self.ui_app.log_msg,
                status_callback=self.ui_app.update_status_ui,
                command_callback=self.handle_direct_music_command,
            )
            self.ui_app.log_msg("语音系统初始化完成，开始测试服务连接...")

            try:
                self.voice_assistant._test_service_connectivity()
            except Exception as e:
                self.ui_app.log_msg(f"⚠️ 服务连接测试异常: {e}")

            self.ui_app.log_msg("启动语音监听线程...")
            self.voice_assistant.start_thread()

            # 启动视觉API监控
            if not self.vision_api_client.is_running():
                self.ui_app.log_msg("启动视觉API监控...")
                self.vision_api_client.start()
                self.ui_app.log_msg("✅ 视觉API监控已启动")

            # 启动毫米波雷达数据获取
            if not self.radar_data_client.is_running():
                self.ui_app.log_msg("启动毫米波雷达数据获取...")
                self.radar_data_client.start()
                self.ui_app.log_msg("✅ 毫米波雷达数据获取已启动")

            identity_info = self.voice_assistant.get_current_identity()
            self.ui_app.log_msg(f"✅ 语音助手启动成功，当前身份: {identity_info['name']}，等待唤醒词：{self.voice_assistant.voice_config['wake_word']}")

            self.voice_agent.tts_provider = self.voice_assistant

            default_identity_id = identity_info['id']
            if self.ui_app.current_identity != default_identity_id:
                self.ui_app.log_msg(f"[INIT] 正在切换到默认身份：{identity_info['name']}")
                self.ui_app.current_identity = default_identity_id
                for id, btn in self.ui_app.identity_buttons.items():
                    if id == default_identity_id:
                        btn.configure(fg_color=PRIMARY_COLOR, text_color=MAIN_TEXT, border_width=1)
                    else:
                        btn.configure(fg_color="transparent", text_color=SECONDARY_TEXT, border_width=1)

        except Exception as e:
            self.ui_app.log_msg(f"❌ 语音助手启动失败: {e}")
            self.voice_assistant = None

    def _get_direct_music_controller(self):
        if self._direct_music_controller is not None:
            return self._direct_music_controller

        project_root = os.path.dirname(os.path.abspath(__file__))
        config_path = os.path.join(project_root, "config.json")
        from pathlib import Path
        from scripts.human_voice_command import (
            CloudMusicClient,
            MusicManifest,
            SmartMusicSystem,
            VLCMusicPlayer,
            load_json,
        )

        config = load_json(Path(config_path))
        music_cfg = config.get("music", {})
        manifest_path = Path(project_root) / music_cfg.get("manifest_path", "music_manifest.json")
        local_root = Path(project_root) / music_cfg.get("local_root", "music")
        cloud_client = CloudMusicClient(config)
        manifest = MusicManifest(manifest_path, local_root=local_root, cloud_client=cloud_client)
        player = VLCMusicPlayer(
            normal_volume=int(music_cfg.get("normal_volume", 70)),
            recognition_volume=int(music_cfg.get("recognition_volume", 20)),
        )
        self.ui_app.log_msg(f"[音乐直控] 当前播放器后端: {player.backend_label()}")
        self._direct_music_controller = SmartMusicSystem(
            manifest,
            player,
            default_scene=music_cfg.get("default_scene", "sleep"),
        )
        return self._direct_music_controller

    def handle_direct_music_command(self, text: str):
        from scripts.human_voice_command import parse_music_command, scene_label

        command = (text or "").strip()
        if not command:
            return None

        music_system = self._get_direct_music_controller()
        parsed_command = parse_music_command(command, music_system.default_scene)
        action = parsed_command.get("action")
        scene = parsed_command.get("scene", music_system.default_scene)
        index = parsed_command.get("index")

        if action == "unknown":
            return None

        self.ui_app.log_msg(f"[音乐直控] 识别到音乐指令: {command}")

        if action == "tell_story":
            return self._tell_reviewed_story(command)
        if action == "stop":
            music_system.player.stop()
            return "已停止播放音乐"
        if action == "pause":
            music_system.pause()
            return "已暂停音乐"
        if action == "resume":
            music_system.resume()
            return "继续播放音乐"
        if action == "next":
            return "已切换下一首" if music_system.next_track() else "没有找到可播放的下一首音乐"
        if action == "previous":
            return "已切换上一首" if music_system.previous_track() else "没有找到可播放的上一首音乐"
        if action == "open_cloud":
            return "已打开云端音乐页面" if music_system.open_cloud_scene(scene, index) else "没有找到可打开的云端音乐页面"
        if action == "play_cloud":
            return f"正在播放云端{scene_label(scene)}" if music_system.play_cloud_scene(scene, index) else "云端音乐暂时不可播放"
        if action == "download_cloud":
            return f"已下载云端{scene_label(scene)}" if music_system.download_cloud_scene(scene, index) else "云端音乐下载失败"
        if action == "upload_cloud":
            return "已上传当前本地音乐" if music_system.upload_current_music() else "当前没有可上传的本地音乐"
        if action == "play_scene":
            if music_system.play_scene(scene, index):
                return f"正在播放{scene_label(music_system.current_scene)}"
            return "没有找到可播放的本地音乐，请先导入音乐文件"

        return None

    async def _tell_reviewed_story(self, command: str):
        from pathlib import Path
        from scripts.human_voice_command import generate_safe_baby_story, load_json

        self.ui_app.log_msg("[故事生成] 正在生成婴幼儿安全故事并进行二次审核...")
        config_path = Path(os.path.dirname(os.path.abspath(__file__))) / "config.json"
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

    def is_music_voice_control_running(self) -> bool:
        return self.music_voice_process is not None and self.music_voice_process.poll() is None

    def start_music_voice_control(self):
        """由主程序托管音乐语音控制脚本，避免用户额外打开终端。"""
        if self.is_music_voice_control_running():
            self.ui_app.log_msg("音乐语音控制已在运行")
            return

        project_root = os.path.dirname(os.path.abspath(__file__))
        script_path = os.path.join(project_root, "scripts", "human_voice_command.py")
        if not os.path.exists(script_path):
            self.ui_app.log_msg(f"❌ 音乐语音控制脚本不存在: {script_path}")
            return

        try:
            env = os.environ.copy()
            env.setdefault("PYTHONIOENCODING", "utf-8")
            self.music_voice_process = subprocess.Popen(
                [sys.executable, script_path],
                cwd=project_root,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                env=env,
            )
            threading.Thread(
                target=self._read_music_voice_output,
                daemon=True,
                name="MusicVoiceOutputThread",
            ).start()
            self.ui_app.log_msg("✅ 音乐语音控制已由主程序启动")
            if hasattr(self.ui_app, "music_voice_btn"):
                self.ui_app.after(0, lambda: self.ui_app.music_voice_btn.configure(text="⏹ 音乐语音", fg_color=PRIMARY_COLOR))
        except Exception as e:
            self.music_voice_process = None
            self.ui_app.log_msg(f"❌ 启动音乐语音控制失败: {e}")

    def _read_music_voice_output(self):
        process = self.music_voice_process
        if not process or not process.stdout:
            return

        try:
            for line in process.stdout:
                line = line.strip()
                if line:
                    self.ui_app.log_msg(f"[音乐语音] {line}")
        finally:
            exit_code = process.poll()
            self.ui_app.log_msg(f"音乐语音控制已退出，退出码: {exit_code}")
            if self.music_voice_process is process:
                self.music_voice_process = None
                if hasattr(self.ui_app, "music_voice_btn"):
                    self.ui_app.after(0, lambda: self.ui_app.music_voice_btn.configure(text="🎙️ 音乐语音", fg_color=ACCENT_COLOR))

    def stop_music_voice_control(self):
        if not self.is_music_voice_control_running():
            self.music_voice_process = None
            self.ui_app.log_msg("音乐语音控制未运行")
            return

        try:
            self.music_voice_process.terminate()
            self.music_voice_process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.music_voice_process.kill()
        except Exception as e:
            self.ui_app.log_msg(f"停止音乐语音控制时出错: {e}")
        finally:
            self.music_voice_process = None
            self.ui_app.log_msg("音乐语音控制已停止")
            if hasattr(self.ui_app, "music_voice_btn"):
                self.ui_app.after(0, lambda: self.ui_app.music_voice_btn.configure(text="🎙️ 音乐语音", fg_color=ACCENT_COLOR))

    def _radar_data_update_loop(self):
        """雷达数据更新循环"""
        while True:
            try:
                # 获取最新数据
                data = self.radar_data_client.get_last_data()
                if data:
                    # 直接打印数据，不更新UI
                    print(f"[RadarData] 心率: {data.get('heart_rate')}, 呼吸率: {data.get('breath_rate')}, 距离: {data.get('distance')} cm")
            except Exception as e:
                print(f"[RadarData] 数据更新失败: {e}")
            # 每1秒更新一次
            time.sleep(1)

    def start(self):
        self.ui_app.log_msg("Baby Agent System: 智能婴儿监护助手 - 所有Agent和Redis客户端已初始化并启动。")
        self.ui_app.mainloop()


if __name__ == "__main__":
    app = SmartCribApp()

    redis_client = getattr(app, "redis_client", None)
    if redis_client and redis_client.is_using_in_memory():
        app.log_msg("⚠️ Redis 未启动，当前使用本地内存消息模式运行")
    elif redis_client:
        app.log_msg("✅ Redis 连接成功！")

    app.mainloop()
