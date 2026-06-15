from __future__ import annotations

from dataclasses import dataclass
import subprocess
from typing import Any, Callable, Sequence


CommandRunner = Callable[[Sequence[str]], subprocess.CompletedProcess[str]]


@dataclass(frozen=True)
class HdmiAudioKeepAliveConfig:
    enabled: bool = True
    sink_keyword: str = "hdmi"
    restore_suspend_on_stop: bool = True
    command_timeout_sec: float = 3.0

    @classmethod
    def from_app_config(cls, config: dict[str, Any]) -> "HdmiAudioKeepAliveConfig":
        output = config.get("audio_output", {}) or {}
        return cls(
            enabled=bool(output.get("keep_hdmi_active", True)),
            sink_keyword=str(output.get("hdmi_sink_keyword", "hdmi") or "hdmi").strip().lower(),
            restore_suspend_on_stop=bool(output.get("restore_suspend_on_stop", True)),
            command_timeout_sec=max(
                1.0,
                min(10.0, float(output.get("keepalive_command_timeout_sec", 3.0))),
            ),
        )


class HdmiAudioKeepAliveService:
    """Keeps the PulseAudio HDMI sink active while the application is running."""

    def __init__(
        self,
        config: HdmiAudioKeepAliveConfig,
        *,
        log_callback: Callable[[str], None] | None = None,
        command_runner: CommandRunner | None = None,
    ):
        self.config = config
        self.log_callback = log_callback
        self._command_runner = command_runner or self._run_command
        self._started = False
        self._sink_name = ""
        self._removed_suspend_modules: list[str] = []

    @classmethod
    def from_app_config(
        cls,
        config: dict[str, Any],
        *,
        log_callback: Callable[[str], None] | None = None,
        command_runner: CommandRunner | None = None,
    ) -> "HdmiAudioKeepAliveService":
        return cls(
            HdmiAudioKeepAliveConfig.from_app_config(config),
            log_callback=log_callback,
            command_runner=command_runner,
        )

    def _run_command(self, command: Sequence[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            list(command),
            check=False,
            capture_output=True,
            text=True,
            timeout=self.config.command_timeout_sec,
        )

    def _log(self, message: str) -> None:
        if self.log_callback:
            self.log_callback(message)

    def _successful_output(self, command: Sequence[str]) -> str:
        result = self._command_runner(command)
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip()
            raise RuntimeError(detail or f"command failed: {' '.join(command)}")
        return result.stdout or ""

    def _find_hdmi_sink(self) -> str:
        output = self._successful_output(("pactl", "list", "short", "sinks"))
        keyword = self.config.sink_keyword
        for line in output.splitlines():
            fields = line.split()
            if len(fields) >= 2 and keyword in fields[1].lower():
                return fields[1]
        return ""

    def _suspend_module_ids(self) -> list[str]:
        output = self._successful_output(("pactl", "list", "short", "modules"))
        module_ids: list[str] = []
        for line in output.splitlines():
            fields = line.split()
            if len(fields) >= 2 and fields[1] == "module-suspend-on-idle":
                module_ids.append(fields[0])
        return module_ids

    def start(self) -> bool:
        if self._started:
            return True
        if not self.config.enabled:
            return False
        try:
            sink_name = self._find_hdmi_sink()
            if not sink_name:
                self._log("[HDMI音频] 未找到 HDMI 输出，跳过保活")
                return False

            removed: list[str] = []
            for module_id in self._suspend_module_ids():
                self._successful_output(("pactl", "unload-module", module_id))
                removed.append(module_id)

            self._successful_output(("pactl", "suspend-sink", sink_name, "0"))
            self._sink_name = sink_name
            self._removed_suspend_modules = removed
            self._started = True
            self._log(f"[HDMI音频] 已关闭空闲挂起，防止首次播报导致屏幕闪黑: {sink_name}")
            return True
        except Exception as exc:
            self._log(f"[HDMI音频] 保活启用失败，不影响语音功能: {exc}")
            return False

    def stop(self) -> None:
        if not self._started:
            return
        self._started = False
        if not self.config.restore_suspend_on_stop or not self._removed_suspend_modules:
            return
        try:
            self._successful_output(("pactl", "load-module", "module-suspend-on-idle"))
            self._log("[HDMI音频] 已恢复 PulseAudio 空闲挂起")
        except Exception as exc:
            self._log(f"[HDMI音频] 恢复空闲挂起失败: {exc}")
