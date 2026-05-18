#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
科大讯飞语音听写 WebSocket 鉴权健康检查 — 凭证、握手、可选短音频链路。

用法（在项目根目录）：
  python scripts/iflytek_auth_check.py
  python scripts/iflytek_auth_check.py --config <config-path>
  python scripts/iflytek_auth_check.py --url "wss://...(完整即时生成的URL)..."

可选：本地调试时打印完整 wss（含 authorization，勿截图外发）：
  python scripts/iflytek_auth_check.py --debug-print-ws-url
  python scripts/iflytek_auth_check.py --skip-handshake --debug-print-ws-url  # 仅生成并打印，不连网

可选：在握手通过后做一次真实听写（需 soundfile 等依赖与有效音频）：
  python scripts/iflytek_auth_check.py --sample-audio <sample-wav> --speach-type mandarin

退出码：0 全部成功；1 凭证/配置未就绪或握手失败（终端已打印排查说明）；2 握手成功但听写失败（若指定了 --sample-audio）。
"""
from __future__ import annotations

import argparse
import json
import os
import ssl
import sys
from pathlib import Path
from typing import Any
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.env_loader import load_project_env
from core.iflytek_ws_auth import (
    build_ws_auth_url_and_date,
    handshake_headers_from_wss_url,
    iflytek_ws_handshake_headers,
)
from core.script_runtime_config import get_config_path, get_env_path, load_project_config


def _load_project_dotenv() -> None:
    """与 main.py 一致：项目根 .env、UTF-8 BOM、不覆盖已存在环境变量。"""
    try:
        load_project_env(ROOT)
    except OSError as e:
        print(f"[环境] 无法读取 .env: {e}")


def _mask(secret: str) -> str:
    s = (secret or "").strip()
    if not s:
        return "<空>"
    if len(s) <= 10:
        return "*" * len(s)
    return f"{s[:3]}***{s[-3:]}(len={len(s)})"


def _read_creds(iflytek: dict[str, Any]) -> tuple[str, str, str]:
    app_id = os.getenv(str(iflytek.get("app_id_env", "IFLYTEK_APP_ID")), "")
    api_key = os.getenv(str(iflytek.get("api_key_env", "IFLYTEK_API_KEY")), "")
    api_secret = os.getenv(str(iflytek.get("api_secret_env", "IFLYTEK_API_SECRET")), "")
    return app_id, api_key, api_secret


def _creds_ready(iflytek: dict[str, Any]) -> bool:
    a, k, s = _read_creds(iflytek)
    return bool(a.strip() and k.strip() and s.strip())


def analyze_credential_layer(iflytek: dict[str, Any], env_path: Path) -> list[str]:
    """返回供打印的诊断行（中文）。"""
    lines: list[str] = []
    ak = str(iflytek.get("app_id_env", "IFLYTEK_APP_ID"))
    kk = str(iflytek.get("api_key_env", "IFLYTEK_API_KEY"))
    sk = str(iflytek.get("api_secret_env", "IFLYTEK_API_SECRET"))

    lines.append(f"[配置] config 中读取的环境变量名: app_id_env={ak}, api_key_env={kk}, api_secret_env={sk}")
    lines.append(f"[文件] .env 路径: {env_path} — 存在: {env_path.is_file()}")

    blocked = []
    for name in (ak, kk, sk):
        if name in os.environ:
            raw = os.environ.get(name, "")
            if isinstance(raw, str) and raw.strip():
                lines.append(f"[变量] {name} = {_mask(raw)} （已由环境提供，本项目不会用 .env 覆盖）")
            else:
                blocked.append(name)

    if blocked:
        lines.append(
            "[严重] 以下变量在系统中已声明但为空或仅空白。"
            "main._load_project_dotenv 不会覆盖已有键 → .env 里填的值将无法生效。"
        )
        for n in blocked:
            lines.append(f"       • 处理空变量后再试: unset {n} （PowerShell 中从「环境变量」删除该用户/系统项）")

    a, k, s = _read_creds(iflytek)
    for label, name, v in (
        ("APP_ID", ak, a),
        ("API_KEY", kk, k),
        ("API_SECRET", sk, s),
    ):
        if (v or "").strip():
            lines.append(f"[变量] {name} ({label}): {_mask(v)} ✓")
        else:
            lines.append(f"[变量] {name} ({label}): <缺失或为空> ✗")

    if not env_path.is_file():
        lines.append("[建议] 项目根放置 .env，或至少在当前 shell / IDE 导出上述三变量。")

    if not _creds_ready(iflytek):
        lines.append("[结论] 凭证层未就绪，无法进行 WebSocket 鉴权握手。")
    else:
        lines.append("[结论] 凭证层基本就绪（三值均非空）。")

    return lines


def _tips_auth_signature_host(host: str, path: str) -> list[str]:
    return [
        "[鉴权/签名 · 排查]",
        "  1）API Key / API Secret 与控制台「语音听写」同一应用完全一致（勿混用别的应用密钥）。",
        "  2）HMAC 使用的 host、GET path 必须与 wss URL 完全一致：此处期望 "
        + f"path={path!r}, host={host or '<从 URL 解析>'}。",
        "  3）若 URL 系复制粘贴，date 会很快过期；请用本脚本默认流程即时生成 authorization。",
        "  4）地域 v1/区域机 与 ws-api.xfyun.cn + /v2/iat 不能混签 — 须在 config.json 对齐 iat_ws_host / iat_ws_path。",
        "  5）系统中若已有空的 IFLYTEK_* 环境变量，.env 不会覆盖，请先删除错误占位。",
    ]


def explain_handshake_failure(
    status_code: int | None,
    resp_body: bytes | str | None,
    host: str,
    path: str,
) -> list[str]:
    """根据 HTTP 状态与响应体给出中文排查方向。"""
    tips: list[str] = []
    body_s = ""
    if resp_body is None:
        body_s = ""
    elif isinstance(resp_body, bytes):
        try:
            body_s = resp_body.decode("utf-8", errors="replace")
        except Exception:
            body_s = repr(resp_body[:200])
    else:
        body_s = str(resp_body)

    tips.append(f"[响应] HTTP 状态: {status_code}")
    if body_s:
        tips.append(f"[响应] 正文: {body_s[:500]}{'…' if len(body_s) > 500 else ''}")

    low_body = body_s.lower()
    if body_s and (
        "x-date header" in low_body or "valid date or x-date" in low_body or "cannot be verified" in low_body
    ):
        tips.extend(
            [
                "[Kong / 网关] 部分区域节点要求在 WebSocket 升级请求的 HTTP 头里提供 Date 或 X-Date，并与 URL 签名中的 date 一致。",
                "  处理方式：本项目已在建连时自动附带 Date、X-Date（见 core/iflytek_ws_auth.py）；请同步最新代码后重试。",
                "  仍失败时请核对：① 密钥与控制台应用一致；② host/path 与签名一致；③ date 为新近生成（勿复制过期 URL）。",
            ]
        )

    if status_code in (401, 403):
        tips.extend(_tips_auth_signature_host(host, path))
        if status_code == 403:
            tips.append("  6）403 还可能表示控制台未开通本产品、黑名单或 IP 策略，请到开放平台核对。")
    elif status_code == 404:
        tips.append("[404] path 错误或该产品线网关不存在，请核对讯飞文档中的完整 WebSocket 路径。")
    elif status_code in (408, 504):
        tips.append("[超时] 服务端或链路超时；检查网络、代理对 wss 的支持。")

    generic = True
    if body_s.strip().startswith("{"):
        try:
            j = json.loads(body_s)
            msg = str(j.get("message", "") or "")
            code = j.get("code")
            tips.append(f"[JSON] message={msg!r} code={code}")
            generic = False
            if "Unauthorized" in msg or "invalid" in msg.lower():
                tips.append("→ 归为鉴权类：密钥、过期时间、签名域/host/path。")
            if "Forbidden" in msg or "配额" in msg or "quota" in msg.lower():
                tips.append("→ 控制台检查套餐、配额、是否开通语音听写。")
        except json.JSONDecodeError:
            pass

    if generic and status_code and status_code not in (401, 403, 404, 408, 504):
        tips.append(f"[通用] 非预期的 HTTP {status_code}，请抓取完整响应并对照讯飞开放平台「错误码」说明。")

    tips.append("[网络] 若出现 SSL、连接被拒绝、超时，检查公司代理、防火墙、DNS。")
    return tips


def explain_generic_exception(exc: BaseException, host: str, path: str) -> list[str]:
    tips = [f"[异常类型] {type(exc).__name__}: {exc}"]
    name = type(exc).__name__
    msg = str(exc).lower()

    if "certificate" in msg or name in ("SSLError", "CERTIFICATE_VERIFY_FAILED"):
        tips.append("[SSL] 可尝试在安装证书的环境运行，或使用本工具不传 --ssl-verify（与工程默认一致）。")

    if "resolve" in msg or "errno 11001" in msg or "getaddrinfo" in msg:
        tips.append("[DNS] 域名无法解析 → 检查网络或 host 字符串是否写错。")

    if "10061" in msg or "actively refused" in msg or "refused the connection" in msg:
        tips.append("[连接] 对端拒绝 TCP 连接，可能是错误端口或由代理截取。")

    if "timed out" in msg or "超时" in str(exc):
        tips.append("[超时] 提高本机出站质量或稍后重试；检查是否需 VPN/代理放行 wss。")

    tips.append(f"[上下文] 目标 host={host} path={path}")
    return tips


def _parse_ws_url_parts(url: str) -> tuple[str, str]:
    """从 wss://host/path? 粗略取 host/path（仅用于日志与部分提示）。"""
    try:
        if "://" in url:
            rest = url.split("://", 1)[1]
        else:
            rest = url
        host_part, _, path_q = rest.partition("/")
        path = "/" + path_q.split("?", 1)[0] if path_q else "/"
        return host_part, path
    except Exception:
        return "", ""


def run_handshake_verbose(
    ws_url: str,
    ssl_verify: bool,
    host_fallback: str,
    path_fallback: str,
    *,
    http_date: str | None = None,
) -> tuple[bool, list[str]]:
    """
    Run handshake and return (ok, printable_lines including troubleshooting on failure).
    """
    logs: list[str] = []

    host_h, path_h = _parse_ws_url_parts(ws_url)
    disp_host = host_h or host_fallback
    disp_path = path_h or path_fallback

    try:
        from websocket import create_connection
        from websocket._exceptions import WebSocketBadStatusException
    except ImportError:
        logs.append("[错误] 请执行: pip install websocket-client")
        return False, logs

    sslopt = {"cert_reqs": ssl.CERT_REQUIRED if ssl_verify else ssl.CERT_NONE}
    logs.append("[握手] 正在连接 WebSocket（仅 TLS + HTTP Upgrade，不发业务音频）…")

    headers = iflytek_ws_handshake_headers(http_date) if http_date else handshake_headers_from_wss_url(ws_url)
    if headers:
        logs.append(f"[握手] 附带 HTTP 头: Date / X-Date（与 URL 内 date 参数一致，满足 Kong 校验）")
    else:
        logs.append("[握手] 未解析到 date 查询参数，未附加 Date 头（若对接区域节点可能 403）")

    try:
        conn_kw: dict[str, Any] = {"sslopt": sslopt, "timeout": 25}
        if headers:
            conn_kw["header"] = headers
        ws = create_connection(ws_url, **conn_kw)
        ws.close()
        logs.append("[成功] HTTP 101，WebSocket 鉴权通过。")
        return True, logs
    except WebSocketBadStatusException as e:
        sc = getattr(e, "status_code", None)
        body = getattr(e, "resp_body", None)
        logs.extend(explain_handshake_failure(sc, body, disp_host, disp_path))
        logs.append("[失败] 网关层拒绝了 WebSocket 升级。")
        return False, logs
    except Exception as e:
        logs.extend(explain_generic_exception(e, disp_host, disp_path))
        logs.append("[失败] 建连异常。")
        return False, logs


def run_sample_transcribe(config: dict[str, Any], wav_path: Path, speach_type: str) -> tuple[bool, str, list[str]]:
    """返回 (ok, text_or_error, log_lines)。"""
    lines: list[str] = []
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))

    try:
        from core.iflytek_ws_asr import transcribe_wav_bytes_with_config
    except ImportError as e:
        lines.append(f"[听写] 无法导入 core.iflytek_ws_asr（缺少 numpy/websocket-client 等）: {e}")
        lines.append("[听写] 请执行: pip install -r requirements.txt")
        return False, "", lines

    if not wav_path.is_file():
        lines.append(f"[听写] 文件不存在: {wav_path}")
        return False, "", lines

    data = wav_path.read_bytes()
    lines.append(f"[听写] 样本: {wav_path} ({len(data)} bytes), speach_type={speach_type!r}")

    try:
        text = transcribe_wav_bytes_with_config(
            data,
            config,
            speach_type,
            accent_override=None,
            log_fn=lambda m: lines.append(m),
        )
        lines.append(f"[成功] 识别文本: {text!r}")
        return True, text, lines
    except ImportError as e:
        lines.append(f"[听写] {e}")
        lines.append("[听写] 请在本解释器下执行: pip install soundfile（或 pip install -r requirements.txt）")
        return False, str(e), lines
    except RuntimeError as e:
        err = str(e)
        lines.append(f"[失败] RuntimeError: {err}")
        lines.extend(diagnose_runtime_asr(err))
        return False, err, lines
    except Exception as e:
        lines.append(f"[失败] {type(e).__name__}: {e}")
        return False, str(e), lines


def diagnose_runtime_asr(msg: str) -> list[str]:
    """对 transcribe 抛出的 RuntimeError 文本做简单归类。"""
    out: list[str] = []
    low = msg.lower()

    if "缺少讯飞凭证" in msg or "credential" in low:
        out.append("[归类] 凭证缺失 → 回到本脚本「凭证层」检查。")

    if "超时" in msg or "timeout" in low:
        out.append("[归类] 等待结果超时 → 检查网络、vad_eos_ms、音频是否过短或静音。")

    if "401" in msg or "unauthorized" in low:
        out.append("[归类] 与握手 401 一致：密钥、签名域、date。")

    if "讯飞 websocket asr" in msg or "websocket" in low:
        out.append("[归类] 服务端在业务 JSON 中返回了错误码 → 摘录 message/code 对照讯飞文档。")

    hints = [
        "检查 iflytek.iat_domain、business_extra 是否与「方言大模型」文档一致。",
        "检查 dialect_map -> accent 是否为该产品支持的口音编码。",
        "尝试短句 16k 单声道 wav，排除音频格式问题。",
    ]
    out.extend(["[建议] " + h for h in hints])
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description="科大讯飞 WebSocket 听写 · 鉴权与错误排查")
    parser.add_argument("--config", default=str(get_config_path(ROOT)), help="配置文件路径")
    parser.add_argument(
        "--url",
        default="",
        help="完整 wss URL（含 authorization/date/host）；不传则根据 config + .env 即时生成",
    )
    parser.add_argument("--ssl-verify", action="store_true", help="校验 TLS（默认不校验，与工程 ASR 一致）")
    parser.add_argument(
        "--sample-audio",
        default="",
        help="握手成功后可选：对本 wav 跑一次听写验证业务层（需完整依赖）",
    )
    parser.add_argument("--speach-type", default="", help="与 --sample-audio 合用，方言键见 config.dialect_map")
    parser.add_argument(
        "--debug-print-ws-url",
        action="store_true",
        help="本地调试用：将完整 wss URL（含敏感 authorization）打印到终端；请勿复制到公开渠道",
    )
    parser.add_argument("--skip-handshake", action="store_true", help="仅检查凭证与环境变量，不连网")
    args = parser.parse_args()

    print("========== 科大讯飞 · 鉴权检查 ==========\n")

    _load_project_dotenv()

    cfg_path = Path(args.config)
    if not cfg_path.is_file():
        print(f"[错误] 找不到配置文件: {cfg_path}")
        return 1

    config = load_project_config(ROOT, cfg_path)
    iflytek = config.get("iflytek") or {}

    print("—— 第一阶段：凭证与环境 ——")
    for line in analyze_credential_layer(iflytek, get_env_path(ROOT)):
        print(line)
    print()

    if not _creds_ready(iflytek):
        return 1

    if args.skip_handshake:
        if args.debug_print_ws_url:
            hu = str(iflytek.get("iat_ws_host", "ws-api.xfyun.cn"))
            pu = str(iflytek.get("iat_ws_path", "/v2/iat"))
            u_in = ((args.url or "").strip()).replace("&amp;", "&")
            u_in = unquote(u_in)
            if u_in:
                print("—— [调试 · 敏感] 使用 --url 的完整 WebSocket URL ——")
                print(u_in)
                print("(未发起握手)")
            else:
                _ia, apk, aps = _read_creds(iflytek)
                gen_u, gen_d = build_ws_auth_url_and_date(hu, pu, apk, aps)
                print("—— [调试 · 敏感] config+凭证 生成的完整 URL（未握手）——")
                print(f"[配置] host={hu} path={pu}")
                print(gen_u)
                print(f"[调试 · 敏感] http_date（与 Date/X-Date 一致）: {gen_d}")
        print("[结束] --skip-handshake：未执行网络握手。")
        return 0

    ws_url = (args.url or "").strip()
    ws_url = unquote(ws_url.replace("&amp;", "&"))

    host = str(iflytek.get("iat_ws_host", "ws-api.xfyun.cn"))
    path = str(iflytek.get("iat_ws_path", "/v2/iat"))

    http_date: str | None = None
    if not ws_url:
        _app_id, api_key, api_secret = _read_creds(iflytek)
        ws_url, http_date = build_ws_auth_url_and_date(host, path, api_key, api_secret)
        print("—— 第二阶段：WebSocket 握手（即时生成 URL） ——")
        print(f"[配置] host={host} path={path}")
        print(f"[调试] URL 长度={len(ws_url)}")
        if args.debug_print_ws_url:
            print("[调试 · 敏感] 完整 WebSocket URL（含 authorization，请勿外发）：")
            print(ws_url)
            print(f"[调试 · 敏感] http_date（与 Date/X-Date 一致）: {http_date}")
        else:
            print("（默认不打印完整 URL；本地调试可加 --debug-print-ws-url）")
        print()

    elif args.debug_print_ws_url:
        print("—— [调试 · 敏感] 使用 --url 的完整 WebSocket URL ——")
        print(ws_url)
        du = handshake_headers_from_wss_url(ws_url)
        hint_extra = (
            f" 已从 URL 解析 date 可用于头: {du}" if du else " URL 若无 date 查询参数则需自行处理。"
        )
        print("[提示] Kong 网关需附带 Date/X-Date；脚本握手时会自动附带。" + hint_extra)

    print("—— 第二阶段：WebSocket 握手 ——")

    ok, log_lines = run_handshake_verbose(
        ws_url,
        ssl_verify=args.ssl_verify,
        host_fallback=host,
        path_fallback=path,
        http_date=http_date,
    )
    for line in log_lines:
        print(line)
    print()

    if not ok:
        print("【结果】失败（退出码 1）。请自上而下阅读「排查」条目。")
        return 1

    if args.sample_audio:
        sp = (args.speach_type or "").strip() or iflytek.get("speach_type") or (
            config.get("asr") or {}
        ).get("speach_type", "mandarin")
        wav = Path(args.sample_audio)
        print("—— 第三阶段：示例音频听写 ——")

        tok, _text, tlines = run_sample_transcribe(config, wav, str(sp))
        for line in tlines:
            print(line)
        print()
        if not tok:
            print("【结果】握手成功但听写失败（退出码 2）。")
            return 2
        print("【结果】凭证 + 握手 + 听写均完成（退出码 0）。")
        return 0

    print("【结果】凭证与握手鉴权正常（退出码 0）。未指定 --sample-audio，未验证业务帧。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
