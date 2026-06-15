"""测试视觉API客户端"""
import sys
import time
from pathlib import Path

# 添加项目根目录到路径
PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.vision_api_client import VisionAPIClient


def on_danger_detected(danger_info):
    """危险检测回调函数"""
    print("\n" + "="*50)
    print("⚠️  检测到危险情况！")
    print(f"ID: {danger_info.get('id')}")
    print(f"描述: {danger_info.get('description')}")
    print(f"时间: {danger_info.get('timestamp')}")
    print(f"图片URL: {danger_info.get('image_url')}")
    print(f"视频URL: {danger_info.get('video_url')}")
    print("="*50 + "\n")


def on_ui_update(vision_items):
    """UI更新回调函数"""
    print(f"\n[UI更新] 收到 {len(vision_items)} 条视觉数据")
    for i, item in enumerate(vision_items[:3]):  # 只显示前3条
        content = item.get('imgcontent', '无描述')
        timestamp = item.get('timestamp', '')
        print(f"  {i+1}. [{timestamp[:8]}] {content[:40]}...")
    if len(vision_items) > 3:
        print(f"  ... 还有 {len(vision_items) - 3} 条数据")
    print()


def main():
    print("开始测试视觉API客户端...")
    print("API地址: http://223.247.96.246:30006/api/faceunderstand/list")
    print()

    # 创建客户端
    client = VisionAPIClient(
        log_callback=print,
        ui_update_callback=on_ui_update
    )
    client.set_danger_callback(on_danger_detected)
    client.set_check_interval(3)  # 每3秒检查一次

    # 启动监控
    print("启动视觉API监控（按Ctrl+C停止）...")
    client.start()

    try:
        # 运行一段时间
        while True:
            time.sleep(1)
            stats = client.get_stats()
            print(f"\r运行状态: 运行中={stats['running']}, 已处理={stats['processed_count']}", end="", flush=True)
    except KeyboardInterrupt:
        print("\n\n停止监控...")
    finally:
        client.stop()
        print("测试完成！")


if __name__ == "__main__":
    main()
