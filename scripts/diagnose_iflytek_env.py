# -*- coding: utf-8 -*-
"""
诊断讯飞 Listen WebSocket：区分「环境变量未加载」与「凭证已读出但远端/协议错误」。

用法（在项目根目录）:
  python scripts/diagnose_iflytek_env.py

说明:
- 会先打印「读取 .env 之前」的三个变量是否在 OS 环境中（若已由系统设置且为空，会用空值占位，.env 不会覆盖）。
- 再加载与 main.py 同逻辑的 .env，打印「读取之后」是否与 iflytek_ws_credentials_ready / build_ws_auth_url 一致。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.iflytek_ws_auth import build_ws_auth_url

CONFIG_PATH = ROOT / "config.json"
ENV_PATH = ROOT / ".env"


def _mask(s: str) -> str:
    s = (s or "").strip()
    if not s:
        return "<空>"
    if len(s) <= 8:
        return "*" * min(len(s), 6) + f"(长度{len(s)})"
    return f"{s[:3]}…{s[-3:]}(长度{len(s)})"


def _read_iflytek_credentials(iflytek_cfg: dict) -> tuple[str, str, str]:
    app_id = os.getenv(iflytek_cfg.get("app_id_env", "IFLYTEK_APP_ID"), "")
    api_key = os.getenv(iflytek_cfg.get("api_key_env", "IFLYTEK_API_KEY"), "")
    api_secret = os.getenv(iflytek_cfg.get("api_secret_env", "IFLYTEK_API_SECRET"), "")
    return app_id, api_key, api_secret


def _iflytek_ws_credentials_ready(config: dict) -> bool:
    app_id, api_key, api_secret = _read_iflytek_credentials(config.get("iflytek") or {})
    return bool((app_id or "").strip() and (api_key or "").strip() and (api_secret or "").strip())


def _load_project_dotenv_like_main() -> None:
    """与 main._load_project_dotenv 保持一致（含 BOM）。不覆盖已存在的环境变量。"""
    if not ENV_PATH.is_file():
        return
    text = ENV_PATH.read_text(encoding="utf-8")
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


def main() -> int:
    print("===== 讯飞 WS 凭证诊断 =====")
    print(f"项目根: {ROOT}")
    print(f".env 路径: {ENV_PATH}  exists={ENV_PATH.is_file()}")
    print(f"config:   {CONFIG_PATH} exists={CONFIG_PATH.is_file()}\n")

    if not CONFIG_PATH.is_file():
        print("找不到 config.json，请先回到项目根或检查脚本路径。")
        return 2

    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        config = json.load(f)
    iflytek = config.get("iflytek") or {}

    ak_env = str(iflytek.get("app_id_env", "IFLYTEK_APP_ID"))
    k_env = str(iflytek.get("api_key_env", "IFLYTEK_API_KEY"))
    s_env = str(iflytek.get("api_secret_env", "IFLYTEK_API_SECRET"))

    def snapshot(keys: tuple[str, ...]):
        out = {}
        for k in keys:
            v = os.getenv(k)
            out[k] = v if v is not None else None
        return out

    before = snapshot((ak_env, k_env, s_env))

    print("[1] 加载 .env 之前（若为 <空> 且系统里也没设同名变量属正常）：")
    for name in (ak_env, k_env, s_env):
        v = before[name]
        print(f"    {name} = {_mask(v or '')}  (是否在 os.environ: {name in os.environ})")
    fixed_empty = []
    for name in (ak_env, k_env, s_env):
        if name in os.environ and not (os.environ.get(name, "") or "").strip():
            fixed_empty.append(name)
    if fixed_empty:
        print("\n⚠ main 的加载规则是「已有键不覆盖」。以下键在环境中已存在但值为空，.env 中的值将无法写入：")
        for n in fixed_empty:
            print(f"    - {n}")

    _load_project_dotenv_like_main()

    print("\n[2] 加载 .env 之后（mask 预览）：")
    for name in (ak_env, k_env, s_env):
        v = os.getenv(name, "")
        print(f"    {name} = {_mask(v)}  (stripped_non_empty={bool((v or '').strip())})")

    ok = _iflytek_ws_credentials_ready(config)
    print("\n[3] iflytek_ws_credentials_ready(config) =>", ok)
    if not ok:
        print("    ⇒ 运行时不会启用讯飞 WebSocket ASR（或会先报缺凭证）；请核对 config 里的 *_env 与 .env 键名完全一致，并处理上面的「已有空变量」警告。")
        return 1

    _app_id, api_key, api_secret = _read_iflytek_credentials(iflytek)
    host = str(iflytek.get("iat_ws_host", "ws-api.xfyun.cn"))
    path = str(iflytek.get("iat_ws_path", "/v2/iat"))

    try:
        url = build_ws_auth_url(host, path, api_key, api_secret)
        print("\n[4] build_ws_auth_url 成功，URL 长度:", len(url), "（不包含明文 secret）")
    except Exception as e:
        print("\n[4] build_ws_auth_url 异常（本地 HMAC/Base64）：", repr(e))
        return 1

    print("\n小结：若能到 [4] 成功，通常说明「读取 .env + 配对 config」已无问题；" "若 main 里仍报错，多为 WebSocket 连接/服务端返回码（鉴权失效、控制台未开通 Listen、网络等）。请粘贴完整报错栈或对端返回 JSON。")

    print("\n===== 自检入口 =====")
    print("请用与本系统一致的方式启动： python main.py")
    print("若以 pytest/import 等方式运行，请先在本进程调用与 main 相同的 _load_project_dotenv()。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
