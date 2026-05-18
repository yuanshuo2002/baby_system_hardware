
import os

# 获取项目根目录
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Redis配置
REDIS_HOST = "localhost"
REDIS_PORT = 6379
REDIS_DB = 0

# 定义 Redis Pub/Sub 的频道
VIDEO_ANOMALY_CHANNEL = "video_anomaly_events"
LANGGRAPH_INPUT_CHANNEL = "langgraph_input_events"
SOOTHING_COMMANDS_CHANNEL = "soothing_commands"
NOTIFICATION_COMMANDS_CHANNEL = "notification_commands"

# 本地安抚音乐和父母语音的存储路径
SOOTHING_AUDIO_DIR = os.path.join(PROJECT_ROOT, "soothing_audio")
PARENT_VOICE_FILE = os.path.join(PROJECT_ROOT, "soothing_audio", "parent_voice.wav")
