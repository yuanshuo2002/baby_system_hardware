from __future__ import annotations

import re
import shutil
import subprocess
from dataclasses import dataclass
from typing import Mapping, Sequence


DEFAULT_LIGHT_CONTROL_NAMES = (
    "brightness",
    "gain",
    "backlight_compensation",
    "white_balance_automatic",
    "power_line_frequency",
    "auto_exposure",
    "exposure_time_absolute",
)


@dataclass(frozen=True)
class CommandResult:
    args: tuple[str, ...]
    returncode: int
    stdout: str
    stderr: str

    @property
    def output(self) -> str:
        return ((self.stdout or "") + (self.stderr or "")).strip()


def has_v4l2_ctl() -> bool:
    return shutil.which("v4l2-ctl") is not None


def run_v4l2_command(args: Sequence[str], timeout_sec: float = 3.0) -> CommandResult:
    command = ("v4l2-ctl", *args)
    if not has_v4l2_ctl():
        return CommandResult(command, 127, "", "v4l2-ctl not found")
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        return CommandResult(
            command,
            124,
            exc.stdout or "",
            (exc.stderr or "") + f"\ntimeout after {timeout_sec:.1f}s",
        )
    except Exception as exc:
        return CommandResult(command, 1, "", str(exc))
    return CommandResult(command, result.returncode, result.stdout or "", result.stderr or "")


def get_control_values(
    device: str,
    names: Sequence[str] = DEFAULT_LIGHT_CONTROL_NAMES,
    timeout_sec: float = 3.0,
) -> dict[str, int]:
    if not names:
        return {}
    result = run_v4l2_command(
        ["-d", device, f"--get-ctrl={','.join(names)}"],
        timeout_sec=timeout_sec,
    )
    return parse_control_values(result.output)


def set_control_values(
    device: str,
    values: Mapping[str, int],
    timeout_sec: float = 3.0,
) -> CommandResult:
    filtered = {name: value for name, value in values.items() if value is not None}
    if not filtered:
        return CommandResult(("v4l2-ctl",), 0, "", "")
    assignments = ",".join(f"{name}={int(value)}" for name, value in filtered.items())
    return run_v4l2_command(
        ["-d", device, f"--set-ctrl={assignments}"],
        timeout_sec=timeout_sec,
    )


def list_controls(device: str, timeout_sec: float = 3.0) -> str:
    return run_v4l2_command(["-d", device, "--list-ctrls"], timeout_sec=timeout_sec).output


def parse_control_values(output: str) -> dict[str, int]:
    values: dict[str, int] = {}
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line or ":" not in line:
            continue
        name, raw_value = line.split(":", 1)
        match = re.search(r"-?\d+", raw_value)
        if match:
            values[name.strip()] = int(match.group(0))
    return values

