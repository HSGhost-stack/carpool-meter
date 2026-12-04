#!/usr/bin/env python3
"""
Antigravity 拼车油表 (Carpool Meter) - 跨平台钩子与状态查询脚本（Windows / Linux / macOS）
- 纯 Python 3 标准库实现，零第三方依赖
- SessionStart：在对话顶部零 Token 消耗渲染全车关联账号实时用量
- PreInvocation：调用模型前校验配额，超额时自动拦截并展示全车用量
- PostInvocation：记录本地 transcript 新增体量并上报服务端
- CLI 模式：--status 查看全车用量 / --calibrate <剩余百分比> 记录官方 /usage 校准值
"""

import argparse
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

# 强制 Windows/Linux 下 stdin/stdout 使用 UTF-8，避免 Windows GBK 编码报错
for _stream in (sys.stdin, sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")
    except Exception:
        pass

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PLUGIN_ROOT = os.environ.get("PLUGIN_ROOT") or os.path.dirname(SCRIPT_DIR)
PLUGIN_DATA = os.environ.get("PLUGIN_DATA") or os.path.join(PLUGIN_ROOT, ".state")


def ensure_dir(path: str):
    try:
        os.makedirs(path, exist_ok=True)
    except Exception:
        pass


def load_config() -> dict:
    """
    配置文件查找顺序：
    1. $PLUGIN_DATA/config.json（持久化目录，更新插件不丢配置）
    2. <插件目录>/config.json（直接改插件目录里的配置也能生效）
    """
    candidates = [
        os.path.join(PLUGIN_DATA, "config.json"),
        os.path.join(PLUGIN_ROOT, "config.json"),
    ]
    for path in candidates:
        if os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                continue
    return {}


def is_configured(cfg: dict) -> bool:
    url = str(cfg.get("server_url") or "").strip()
    if not url or "你的Linux服务器IP" in url:
        return False
    return bool(str(cfg.get("member") or "").strip())


def api_request(cfg: dict, method: str, path: str, payload: dict = None) -> dict:
    base = str(cfg["server_url"]).rstrip("/")
    url = f"{base}{path}"
    timeout = float(cfg.get("timeout_seconds", 3))
    headers = {"Accept": "application/json"}
    token = str(cfg.get("team_token") or "")
    if token:
        headers["X-Team-Token"] = token

    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"

    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def get_state_file() -> str:
    ensure_dir(PLUGIN_DATA)
    return os.path.join(PLUGIN_DATA, "transcript_offsets.json")


def read_offsets() -> dict:
    path = get_state_file()
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def write_offsets(offsets: dict):
    # 只保留最近 50 个会话，防止状态文件无限增长
    if len(offsets) > 50:
        items = sorted(offsets.items(), key=lambda kv: kv[1].get("ts", 0), reverse=True)[:50]
        offsets = dict(items)
    try:
        with open(get_state_file(), "w", encoding="utf-8") as f:
            json.dump(offsets, f, ensure_ascii=False)
    except Exception:
        pass


def get_transcript_delta(transcript_path: str, update_offset: bool = False) -> int:
    if not transcript_path or not os.path.isfile(transcript_path):
        return 0
    try:
        size = os.path.getsize(transcript_path)
    except Exception:
        return 0

    key = hashlib.md5(transcript_path.encode("utf-8", errors="ignore")).hexdigest()
    offsets = read_offsets()
    prev = int(offsets.get(key, {}).get("size", 0))
    delta = max(0, size - prev) if prev > 0 else min(size, 4000)

    if update_offset:
        offsets[key] = {"size": size, "ts": time.time()}
        write_offsets(offsets)
    return delta


def format_team_markdown(summary: dict, current_member: str, header: str = "") -> str:
    short_h = int(summary.get("window_short_hours", 5))
    long_d = int(summary.get("window_long_days", 7))
    short_enabled = bool(summary.get("enable_short_window_limit", False))
    parts = []
    for m in summary.get("members", []):
        tag = f"**{m['display_name']}(你)**" if m["member"] == current_member else m["display_name"]
        if short_enabled:
            parts.append(f"{tag} `{m['short_pct']}%` (周 `{m['long_pct']}%`)")
        else:
            parts.append(f"{tag} 周 `{m['long_pct']}%` (近{short_h}h `{m['short_points']}分`)")

    line = " ｜ ".join(parts) if parts else "暂无记录"
    if header:
        title = header
    elif short_enabled:
        title = f"车队近 {short_h}h 额度账本（全车估算已用 {summary.get('team_short_pct', 0)}% / 周 {summary.get('team_long_pct', 0)}%）"
    else:
        title = f"车队近 {long_d} 天周额度账本（全车估算已用 {summary.get('team_long_pct', 0)}%，{short_h}h 限制已关）"

    lines = [f"> **{title}**", f"> {line}"]
    cal = summary.get("latest_calibration")
    if cal:
        cal_t = time.strftime("%m-%d %H:%M", time.localtime(cal["ts"]))
        lines.append(f"> 官方 `/usage` 最近校准（{cal_t}）：剩余 `{cal['official_remaining_pct']}%`")
    return "\n".join(lines)


def format_status_cli(summary: dict, current_member: str) -> str:
    short_h = int(summary.get("window_short_hours", 5))
    long_d = int(summary.get("window_long_days", 7))
    short_enabled = bool(summary.get("enable_short_window_limit", False))
    short_tag = f"{summary['team_short_points']} / {summary['team_short_pool']} 分（{summary['team_short_pct']}%）" if short_enabled else f"{summary['team_short_points']} 分（仅统计，未开启 {short_h}h 拦截）"
    lines = [
        f"=== 车队共享额度实时汇总 ===",
        f"全车近 {short_h}h 合计：{short_tag}",
        f"全车近 {long_d}d 合计：{summary['team_long_points']} / {summary['team_long_pool']} 分（{summary['team_long_pct']}%）",
        "",
        "【关联成员明细】",
    ]
    for m in summary.get("members", []):
        me_mark = " <- 当前本机" if m["member"] == current_member else ""
        last_str = (
            time.strftime("%m-%d %H:%M:%S", time.localtime(m["last_ts"]))
            if m.get("last_ts")
            else "从未活跃"
        )
        short_part = f"{short_h}h: {m['short_points']}/{m['short_limit']}分 ({m['short_pct']}%, {m['short_calls']}次)" if short_enabled else f"{short_h}h活跃: {m['short_points']}分 ({m['short_calls']}次)"
        lines.append(
            f"- {m['display_name']} ({m['member']}){me_mark} | "
            f"{short_part} | "
            f"{long_d}d: {m['long_points']}/{m['long_limit']}分 ({m['long_pct']}%, {m['long_calls']}次) | "
            f"活跃: {last_str}"
        )
        models = m.get("models_short", [])
        if models:
            m_desc = ", ".join(f"{x['model']}:{x['calls']}次/{x['points']}分" for x in models)
            lines.append(f"    近{short_h}h模型分布：{m_desc}")

    cal = summary.get("latest_calibration")
    if cal:
        cal_t = time.strftime("%m-%d %H:%M", time.localtime(cal["ts"]))
        lines.append("")
        lines.append(
            f"最近官方 /usage 校准：{cal_t} 由 {cal['member']} 记录「官方剩余 {cal['official_remaining_pct']}%」"
            + (f"（{cal['note']}）" if cal.get("note") else "")
        )
    return "\n".join(lines)


def make_user_only_banner(markdown_text: str) -> dict:
    # systemMessage 留空 + metadata.user_markdown 渲染给用户看，模型完全不读取，零 Token 消耗
    return {
        "systemMessage": {
            "systemMessage": "",
            "metadata": {
                "user_markdown": markdown_text
            }
        }
    }


def read_hook_stdin() -> dict:
    raw = sys.stdin.read()
    if not raw.strip():
        return {}
    try:
        return json.loads(raw)
    except Exception:
        return {}


def emit_json(obj: dict):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False))
    sys.stdout.flush()


def handle_session_start(cfg: dict, hook_input: dict):
    if not is_configured(cfg):
        emit_json(
            {
                "injectSteps": [
                    make_user_only_banner(
                        "> **拼车油表未配置**：请复制 `config.example.json` 为 `config.json` 并填入服务器地址、密钥和成员 ID。"
                    )
                ]
            }
        )
        return

    if not cfg.get("show_banner_on_session_start", True):
        emit_json({})
        return

    # 记录初始 transcript 偏移，避免把历史文件算成新消耗
    transcript_path = hook_input.get("transcriptPath", "")
    if transcript_path:
        get_transcript_delta(transcript_path, update_offset=True)

    member = cfg["member"]
    try:
        query = urllib.parse.urlencode({"member": member})
        summary = api_request(cfg, "GET", f"/api/status?{query}")
        md = format_team_markdown(summary, member)
        emit_json({"injectSteps": [make_user_only_banner(md)]})
    except Exception as e:
        emit_json(
            {
                "injectSteps": [
                    make_user_only_banner(f"> **拼车油表提示**：暂无法连接记账服务器（`{e}`），当前按本地放行模式运行。")
                ]
            }
        )


def handle_pre_invocation(cfg: dict, hook_input: dict):
    if not is_configured(cfg):
        emit_json({})
        return

    member = cfg["member"]
    model = str(hook_input.get("modelName") or "auto")
    try:
        res = api_request(cfg, "POST", "/api/check", {"member": member, "model": model})
    except Exception as e:
        if cfg.get("fail_open", True):
            emit_json({})
        else:
            emit_json(
                {
                    "injectSteps": [
                        {"errorMessage": {"userMessage": f"【拼车油表拦截】无法连接记账服务器（{e}），且已关闭离线放行。"}}
                    ],
                    "terminationBehavior": "terminate",
                }
            )
        return

    if not res.get("allowed", True):
        summary = res.get("summary") or {}
        team_md = format_team_markdown(summary, member, header="当前全车关联账号实时用量")
        msg = f"{res.get('reason', '【拼车油表拦截】已达个人配额上限。')}\n\n{team_md}"
        emit_json(
            {
                "injectSteps": [{"errorMessage": {"userMessage": msg}}],
                "terminationBehavior": "terminate",
            }
        )
        return

    warning = res.get("warning") or ""
    if warning:
        summary = res.get("summary") or {}
        md = f"> **{warning}**\n" + format_team_markdown(summary, member)
        emit_json({"injectSteps": [make_user_only_banner(md)], "terminationBehavior": ""})
        return

    emit_json({})


def handle_post_invocation(cfg: dict, hook_input: dict):
    if not is_configured(cfg):
        emit_json({})
        return

    member = cfg["member"]
    model = str(hook_input.get("modelName") or "auto")
    conversation_id = str(hook_input.get("conversationId") or "")
    transcript_path = str(hook_input.get("transcriptPath") or "")
    chars_delta = get_transcript_delta(transcript_path, update_offset=True)

    try:
        api_request(
            cfg,
            "POST",
            "/api/report",
            {
                "member": member,
                "model": model,
                "chars_delta": chars_delta,
                "conversation_id": conversation_id,
            },
        )
    except Exception:
        # 上报失败不打断用户当前会话
        pass

    emit_json({})


def main():
    parser = argparse.ArgumentParser(description="Antigravity 拼车油表 (Carpool Meter)")
    parser.add_argument(
        "mode",
        nargs="?",
        choices=["session_start", "pre_invocation", "post_invocation"],
        help="由 Antigravity Hook 调用的事件模式",
    )
    parser.add_argument("--status", action="store_true", help="查看全车关联账号实时用量")
    parser.add_argument(
        "--calibrate",
        type=float,
        metavar="PCT",
        help="上报一次官方 /usage 看到的剩余百分比（0~100）用于车队校准",
    )
    parser.add_argument("--note", default="", help="校准备注")
    args = parser.parse_args()

    cfg = load_config()

    if args.status:
        if not is_configured(cfg):
            print("尚未配置 config.json，请先填入 server_url、team_token 和 member。")
            sys.exit(1)
        query = urllib.parse.urlencode({"member": cfg["member"]})
        summary = api_request(cfg, "GET", f"/api/status?{query}")
        print(format_status_cli(summary, cfg["member"]))
        return

    if args.calibrate is not None:
        if not is_configured(cfg):
            print("尚未配置 config.json，请先填入 server_url、team_token 和 member。")
            sys.exit(1)
        res = api_request(
            cfg,
            "POST",
            "/api/calibrate",
            {
                "member": cfg["member"],
                "official_remaining_pct": args.calibrate,
                "note": args.note,
            },
        )
        print(f"已记录官方校准：剩余 {res['official_remaining_pct']}%")
        return

    hook_input = read_hook_stdin()
    if args.mode == "session_start":
        handle_session_start(cfg, hook_input)
    elif args.mode == "pre_invocation":
        handle_pre_invocation(cfg, hook_input)
    elif args.mode == "post_invocation":
        handle_post_invocation(cfg, hook_input)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
