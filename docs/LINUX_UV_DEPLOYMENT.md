# Linux + uv 本地化部署记录

## 目标

本项目从 Windows 压缩包解压到 Ubuntu 后，必须先完成 Linux + uv 的基础部署，再继续做毫米波能力接入。

## 已做的本地化处理

- 新增 `pyproject.toml`，项目依赖由 uv 接管。
- `setup.sh` 改为 uv 优先：自动定位或安装 `uv`，再执行 `uv sync`。
- 旧 `.venv` 如果不是 Linux 虚拟环境，会被改名为 `.venv_windows_backup_时间戳`，不直接删除。
- 新增 `scripts/linux_env_check.py`，用于检查 Linux 平台、桌面显示、摄像头、音频、VLC、用户组权限。

## 推荐命令

```bash
cd /home/rpdzkj/babyagent/baby_agent_system唤醒对接视觉2.0/baby_agent_system唤醒对接视觉2.0
bash setup.sh
uv run python -m py_compile main.py
uv run python -m py_compile core/*.py
uv run python tests/smoke/import_smoke.py
```

## 注意事项

- GUI 需要 `DISPLAY` 或 `WAYLAND_DISPLAY`，无桌面环境只能做导入和服务层验证。
- 摄像头在 Linux 下使用 `/dev/video*` 和 OpenCV `CAP_V4L2`，用户通常需要在 `video` 组。
- 音频采集/播放依赖 PortAudio、ALSA、VLC/libVLC，用户通常需要在 `audio` 组。
- 不要继续使用压缩包内带来的 Windows `.venv/Lib` 环境。
