#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = PROJECT_ROOT / "config.json"
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from adapters.radar_api import DEFAULT_RADAR_API_URL, RadarDataClient


def _load_config() -> dict[str, Any]:
    if not CONFIG_PATH.is_file():
        return {}
    with CONFIG_PATH.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    return data if isinstance(data, dict) else {}


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify mmWave radar client startup/stop logic.")
    parser.add_argument("--duration", type=float, default=2.0, help="Seconds to keep the radar worker running.")
    parser.add_argument("--request-timeout", type=float, default=2.0, help="HTTP timeout used during startup check.")
    args = parser.parse_args()

    config = _load_config()
    radar_cfg = config.get("radar", {}) if isinstance(config.get("radar", {}), dict) else {}
    logs: list[str] = []

    def log(message: str) -> None:
        logs.append(message)
        print(f"[radar-check] {message}")

    client = RadarDataClient(
        api_url=str(radar_cfg.get("api_url") or DEFAULT_RADAR_API_URL),
        log_callback=log,
        update_interval_sec=float(radar_cfg.get("update_interval_sec", 5.0)),
        request_timeout_sec=args.request_timeout,
        max_update_interval_sec=float(radar_cfg.get("max_update_interval_sec", 60.0)),
        historical_after_sec=float(radar_cfg.get("historical_after_sec", 3600.0)),
        error_log_interval_sec=float(radar_cfg.get("error_log_interval_sec", 30.0)),
        stop_join_timeout_sec=max(0.5, args.request_timeout + 0.5),
    )

    started = client.start()
    time.sleep(max(0.1, args.duration))
    running_during_check = client.is_running()
    last_data_seen = client.get_last_data() is not None
    client.stop()

    print(f"[radar-check] started={started}")
    print(f"[radar-check] running_during_check={running_during_check}")
    print(f"[radar-check] worker_alive_after_stop={client.worker_alive()}")
    print(f"[radar-check] last_data_seen={last_data_seen}")
    print(f"[radar-check] final_status={client.status()}")

    if not running_during_check:
        print("[radar-check] FAIL: radar worker did not stay running during startup check")
        return 1
    if client.worker_alive():
        print("[radar-check] FAIL: radar worker is still alive after stop")
        return 1
    print("[radar-check] OK: startup/stop logic works; data validity was not asserted")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
