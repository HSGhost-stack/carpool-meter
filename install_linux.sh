#!/usr/bin/env bash
set -euo pipefail

# Linux / macOS 一键安装「拼车油表 (Carpool Meter)」Antigravity 插件
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
SRC_DIR="$SCRIPT_DIR/plugin/carpool-meter"
TARGET_DIR="${HOME}/.gemini/config/plugins/carpool-meter"

if ! command -v python3 >/dev/null 2>&1; then
  echo "[错误] 未找到 python3，请先安装 Python 3。"
  exit 1
fi

PY_BIN="$(command -v python3)"
echo "检测到 Python 3: $PY_BIN"

mkdir -p "$(dirname "$TARGET_DIR")"
rm -rf "$TARGET_DIR"
cp -R "$SRC_DIR" "$TARGET_DIR"
chmod +x "$TARGET_DIR/scripts/quota_hook.py"

# 写入本机明确可用的 python3 路径到 hooks.json
"$PY_BIN" - "$TARGET_DIR/hooks.json" "$PY_BIN" <<'PYEOF'
import json, sys
hooks_path, py_bin = sys.argv[1], sys.argv[2]
with open(hooks_path, "r", encoding="utf-8") as f:
    data = json.load(f)
for group in data.values():
    for event_name in ("SessionStart", "PreInvocation", "PostInvocation"):
        for item in group.get(event_name, []):
            cmd = item.get("command", "")
            if cmd.startswith("python3 "):
                item["command"] = f'"{py_bin}" ' + cmd[len("python3 "):]
with open(hooks_path, "w", encoding="utf-8") as f:
    json.dump(data, f, ensure_ascii=False, indent=2)
PYEOF

echo ""
echo "=== 配置车队记账服务端信息（直接回车可稍后手动编辑 config.json）==="
read -r -p "Linux 记账服务地址 (例如 http://1.2.3.4:18765): " SERVER_URL || true
read -r -p "车队共享密钥 (team_token): " TEAM_TOKEN || true
read -r -p "你的成员 ID (例如 member-a / member-b / member-c): " MEMBER_ID || true

if [[ -n "${SERVER_URL:-}" && -n "${MEMBER_ID:-}" ]]; then
  "$PY_BIN" - "$TARGET_DIR/config.json" "$SERVER_URL" "${TEAM_TOKEN:-}" "$MEMBER_ID" <<'PYEOF'
import json, sys
cfg_path, url, token, member = sys.argv[1:5]
cfg = {
    "server_url": url.strip().rstrip("/"),
    "team_token": token.strip(),
    "member": member.strip(),
    "fail_open": True,
    "show_banner_on_session_start": True,
    "timeout_seconds": 3,
}
with open(cfg_path, "w", encoding="utf-8") as f:
    json.dump(cfg, f, ensure_ascii=False, indent=2)
PYEOF
  echo "已生成配置文件: $TARGET_DIR/config.json"
else
  cp "$TARGET_DIR/config.example.json" "$TARGET_DIR/config.json"
  echo "已复制模板配置，请稍后编辑: $TARGET_DIR/config.json"
fi

echo ""
echo "安装完成！插件目录: $TARGET_DIR"
echo "下一步：在 Antigravity 的 Plugins / Customizations 页面启用「拼车油表 (Carpool Meter) (carpool-meter)」。"
echo "可用命令测试连通性: \"$PY_BIN\" \"$TARGET_DIR/scripts/quota_hook.py\" --status"
