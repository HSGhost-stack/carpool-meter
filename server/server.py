#!/usr/bin/env python3
"""
Antigravity 3人拼车共享额度记账与限流服务端
- 仅使用 Python 3 标准库（http.server + sqlite3），零第三方依赖
- 支持 5 小时滚动窗口 + 7 天滚动窗口统计与限额校验
- 内置极简 Web 实时看板，手机/电脑浏览器随时查看全车关联成员用量
"""

import argparse
import html
import json
import os
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

DEFAULT_CONFIG = {
    "host": "0.0.0.0",
    "port": 18765,
    "team_token": "change-me-to-a-strong-secret",
    "db_path": "carpool_meter.db",
    "window_short_hours": 5,
    "window_long_days": 7,
    "default_short_limit": 333.0,
    "default_long_limit": 3333.0,
    "total_short_pool": 1000.0,
    "total_long_pool": 10000.0,
    "allow_light_models_over_quota": True,
    "light_model_keywords": ["flash", "lite", "hydrogen"],
    "model_weights": [
        {"keyword": "flash", "weight": 1.0},
        {"keyword": "lite", "weight": 1.0},
        {"keyword": "hydrogen", "weight": 1.0},
        {"keyword": "opus", "weight": 8.0},
        {"keyword": "ultra", "weight": 8.0},
        {"keyword": "high", "weight": 6.0},
        {"keyword": "deep", "weight": 6.0},
        {"keyword": "pro", "weight": 4.0},
        {"keyword": "neon", "weight": 4.0},
        {"keyword": "sonnet", "weight": 4.0},
    ],
    "default_model_weight": 3.0,
    "chars_per_point": 4000.0,
    "members": {
        "member-a": {"display_name": "队友A", "short_limit": 333.0, "long_limit": 3333.0},
        "member-b": {"display_name": "队友B", "short_limit": 333.0, "long_limit": 3333.0},
        "member-c": {"display_name": "队友C", "short_limit": 333.0, "long_limit": 3333.0},
    },
}


class QuotaStore:
    def __init__(self, config: dict):
        self.config = config
        self.lock = threading.Lock()
        self.db_path = config["db_path"]
        self._init_db()

    def _connect(self):
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self):
        with self.lock:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS usage_events (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        ts REAL NOT NULL,
                        member TEXT NOT NULL,
                        model TEXT NOT NULL,
                        points REAL NOT NULL,
                        chars_delta INTEGER NOT NULL DEFAULT 0,
                        conversation_id TEXT DEFAULT ''
                    )
                    """
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_usage_ts ON usage_events(ts)"
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_usage_member_ts ON usage_events(member, ts)"
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS calibration_snapshots (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        ts REAL NOT NULL,
                        member TEXT NOT NULL,
                        official_remaining_pct REAL NOT NULL,
                        note TEXT DEFAULT ''
                    )
                    """
                )
                conn.commit()
            finally:
                conn.close()

    def get_model_weight(self, model_name: str) -> float:
        lowered = (model_name or "").lower()
        for item in self.config.get("model_weights", []):
            if item["keyword"].lower() in lowered:
                return float(item["weight"])
        return float(self.config.get("default_model_weight", 3.0))

    def is_light_model(self, model_name: str) -> bool:
        lowered = (model_name or "").lower()
        return any(
            kw.lower() in lowered
            for kw in self.config.get("light_model_keywords", [])
        )

    def get_member_limits(self, member: str) -> dict:
        members = self.config.get("members", {})
        info = members.get(member, {})
        return {
            "display_name": info.get("display_name", member),
            "short_limit": float(
                info.get("short_limit", self.config.get("default_short_limit", 333.0))
            ),
            "long_limit": float(
                info.get("long_limit", self.config.get("default_long_limit", 3333.0))
            ),
        }

    def calc_points(self, model_name: str, chars_delta: int) -> float:
        weight = self.get_model_weight(model_name)
        chars_per_point = max(1.0, float(self.config.get("chars_per_point", 4000.0)))
        extra = max(0, int(chars_delta)) / chars_per_point
        return round((1.0 + extra) * weight, 2)

    def record_usage(
        self,
        member: str,
        model: str,
        chars_delta: int = 0,
        conversation_id: str = "",
        points: float = None,
    ) -> dict:
        now = time.time()
        pts = (
            round(float(points), 2)
            if points is not None
            else self.calc_points(model, chars_delta)
        )
        with self.lock:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    INSERT INTO usage_events (ts, member, model, points, chars_delta, conversation_id)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (now, member, model or "unknown", pts, max(0, int(chars_delta)), conversation_id or ""),
                )
                # 自动清理 30 天前的旧记录，避免数据库膨胀
                conn.execute("DELETE FROM usage_events WHERE ts < ?", (now - 30 * 86400,))
                conn.commit()
            finally:
                conn.close()
        return {"recorded_points": pts, "ts": now}

    def record_calibration(self, member: str, official_remaining_pct: float, note: str = "") -> dict:
        now = time.time()
        pct = max(0.0, min(100.0, float(official_remaining_pct)))
        with self.lock:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    INSERT INTO calibration_snapshots (ts, member, official_remaining_pct, note)
                    VALUES (?, ?, ?, ?)
                    """,
                    (now, member, pct, note or ""),
                )
                conn.commit()
            finally:
                conn.close()
        return {"ts": now, "official_remaining_pct": pct}

    def get_summary(self, current_member: str = "") -> dict:
        now = time.time()
        short_hours = float(self.config.get("window_short_hours", 5))
        long_days = float(self.config.get("window_long_days", 7))
        short_cutoff = now - short_hours * 3600
        long_cutoff = now - long_days * 86400

        with self.lock:
            conn = self._connect()
            try:
                short_rows = conn.execute(
                    """
                    SELECT member,
                           SUM(points) AS total_points,
                           COUNT(*) AS calls,
                           MAX(ts) AS last_ts
                    FROM usage_events
                    WHERE ts >= ?
                    GROUP BY member
                    """,
                    (short_cutoff,),
                ).fetchall()

                long_rows = conn.execute(
                    """
                    SELECT member,
                           SUM(points) AS total_points,
                           COUNT(*) AS calls,
                           MAX(ts) AS last_ts
                    FROM usage_events
                    WHERE ts >= ?
                    GROUP BY member
                    """,
                    (long_cutoff,),
                ).fetchall()

                model_rows = conn.execute(
                    """
                    SELECT member, model, COUNT(*) AS calls, SUM(points) AS points
                    FROM usage_events
                    WHERE ts >= ?
                    GROUP BY member, model
                    ORDER BY points DESC
                    """,
                    (short_cutoff,),
                ).fetchall()

                recent_rows = conn.execute(
                    """
                    SELECT ts, member, model, points, chars_delta
                    FROM usage_events
                    ORDER BY ts DESC
                    LIMIT 15
                    """
                ).fetchall()

                cal_row = conn.execute(
                    """
                    SELECT ts, member, official_remaining_pct, note
                    FROM calibration_snapshots
                    ORDER BY ts DESC
                    LIMIT 1
                    """
                ).fetchone()
            finally:
                conn.close()

        short_map = {r["member"]: dict(r) for r in short_rows}
        long_map = {r["member"]: dict(r) for r in long_rows}
        models_by_member = {}
        for r in model_rows:
            models_by_member.setdefault(r["member"], []).append(
                {
                    "model": r["model"],
                    "calls": int(r["calls"]),
                    "points": round(float(r["points"]), 2),
                }
            )

        all_member_ids = list(self.config.get("members", {}).keys())
        for m in list(short_map.keys()) + list(long_map.keys()):
            if m not in all_member_ids:
                all_member_ids.append(m)
        if current_member and current_member not in all_member_ids:
            all_member_ids.append(current_member)

        members_summary = []
        team_short_points = 0.0
        team_long_points = 0.0

        for mid in all_member_ids:
            limits = self.get_member_limits(mid)
            s_pts = round(float(short_map.get(mid, {}).get("total_points") or 0.0), 2)
            s_calls = int(short_map.get(mid, {}).get("calls") or 0)
            l_pts = round(float(long_map.get(mid, {}).get("total_points") or 0.0), 2)
            l_calls = int(long_map.get(mid, {}).get("calls") or 0)
            last_ts = long_map.get(mid, {}).get("last_ts")

            team_short_points += s_pts
            team_long_points += l_pts

            s_limit = limits["short_limit"]
            l_limit = limits["long_limit"]

            members_summary.append(
                {
                    "member": mid,
                    "display_name": limits["display_name"],
                    "short_points": s_pts,
                    "short_limit": s_limit,
                    "short_pct": round((s_pts / s_limit * 100.0) if s_limit > 0 else 0.0, 1),
                    "short_calls": s_calls,
                    "long_points": l_pts,
                    "long_limit": l_limit,
                    "long_pct": round((l_pts / l_limit * 100.0) if l_limit > 0 else 0.0, 1),
                    "long_calls": l_calls,
                    "last_ts": last_ts,
                    "models_short": models_by_member.get(mid, []),
                }
            )

        total_short_pool = float(self.config.get("total_short_pool", 1000.0))
        total_long_pool = float(self.config.get("total_long_pool", 10000.0))

        return {
            "now": now,
            "window_short_hours": short_hours,
            "window_long_days": long_days,
            "team_short_points": round(team_short_points, 2),
            "team_short_pool": total_short_pool,
            "team_short_pct": round(
                (team_short_points / total_short_pool * 100.0) if total_short_pool > 0 else 0.0,
                1,
            ),
            "team_long_points": round(team_long_points, 2),
            "team_long_pool": total_long_pool,
            "team_long_pct": round(
                (team_long_points / total_long_pool * 100.0) if total_long_pool > 0 else 0.0,
                1,
            ),
            "members": members_summary,
            "recent": [dict(r) for r in recent_rows],
            "latest_calibration": dict(cal_row) if cal_row else None,
        }

    def check_member(self, member: str, model_name: str = "") -> dict:
        summary = self.get_summary(current_member=member)
        me = next((m for m in summary["members"] if m["member"] == member), None)
        if not me:
            return {"allowed": True, "warning": "", "reason": "", "summary": summary}

        is_light = self.is_light_model(model_name)
        allow_light = bool(self.config.get("allow_light_models_over_quota", True))

        exceeded_short = me["short_points"] >= me["short_limit"]
        exceeded_long = me["long_points"] >= me["long_limit"]

        if exceeded_short or exceeded_long:
            if is_light and allow_light:
                return {
                    "allowed": True,
                    "warning": (
                        f"你的配额已达上限（5h {me['short_pct']}% / 7d {me['long_pct']}%），"
                        f"当前为轻量模型 ({model_name}) 已豁免放行。"
                    ),
                    "reason": "",
                    "summary": summary,
                    "me": me,
                }
            which = (
                f"{int(summary['window_short_hours'])}小时窗口 ({me['short_points']}/{me['short_limit']}, {me['short_pct']}%)"
                if exceeded_short
                else f"{int(summary['window_long_days'])}天窗口 ({me['long_points']}/{me['long_limit']}, {me['long_pct']}%)"
            )
            tip = "可切换轻量模型（如 Flash）继续使用，或等待窗口刷新。" if allow_light else "请等待窗口刷新或与队友协商。"
            return {
                "allowed": False,
                "warning": "",
                "reason": f"【拼车油表拦截】你（{me['display_name']}）已达到 {which} 上限。{tip}",
                "summary": summary,
                "me": me,
            }

        warning = ""
        if me["short_pct"] >= 80.0:
            warning = f"提醒：你本轮 {int(summary['window_short_hours'])}h 配额已用 {me['short_pct']}%（{me['short_points']}/{me['short_limit']}），建议简单任务切 Flash。"
        elif me["long_pct"] >= 80.0:
            warning = f"提醒：你本周 {int(summary['window_long_days'])}d 配额已用 {me['long_pct']}%（{me['long_points']}/{me['long_limit']}）。"

        return {
            "allowed": True,
            "warning": warning,
            "reason": "",
            "summary": summary,
            "me": me,
        }


def render_dashboard_html(summary: dict) -> str:
    rows_html = []
    for m in summary["members"]:
        s_pct = min(100.0, m["short_pct"])
        l_pct = min(100.0, m["long_pct"])
        s_color = "#dc2626" if m["short_pct"] >= 100 else ("#d97706" if m["short_pct"] >= 80 else "#2563eb")
        l_color = "#dc2626" if m["long_pct"] >= 100 else ("#d97706" if m["long_pct"] >= 80 else "#059669")
        model_tags = " ".join(
            f"<span class='tag'>{html.escape(item['model'])}: {item['calls']}次/{item['points']}分</span>"
            for item in m.get("models_short", [])
        ) or "<span class='muted'>本窗口暂无调用</span>"
        last_str = (
            time.strftime("%m-%d %H:%M:%S", time.localtime(m["last_ts"]))
            if m.get("last_ts")
            else "从未活跃"
        )
        rows_html.append(
            f"""
            <div class="card">
              <div class="card-head">
                <strong>{html.escape(m['display_name'])}</strong>
                <span class="muted">ID: {html.escape(m['member'])} · 最近活跃: {last_str}</span>
              </div>
              <div class="metric">
                <div class="label">近 {int(summary['window_short_hours'])} 小时：{m['short_points']} / {m['short_limit']} 分（{m['short_pct']}%，{m['short_calls']} 次）</div>
                <div class="bar"><div class="fill" style="width:{s_pct}%;background:{s_color}"></div></div>
              </div>
              <div class="metric">
                <div class="label">近 {int(summary['window_long_days'])} 天：{m['long_points']} / {m['long_limit']} 分（{m['long_pct']}%，{m['long_calls']} 次）</div>
                <div class="bar"><div class="fill" style="width:{l_pct}%;background:{l_color}"></div></div>
              </div>
              <div class="tags">{model_tags}</div>
            </div>
            """
        )

    recent_html = []
    for r in summary.get("recent", []):
        t_str = time.strftime("%m-%d %H:%M:%S", time.localtime(r["ts"]))
        recent_html.append(
            f"<tr><td>{t_str}</td><td>{html.escape(r['member'])}</td>"
            f"<td>{html.escape(r['model'])}</td><td>{r['points']}</td><td>{r['chars_delta']}</td></tr>"
        )

    cal = summary.get("latest_calibration")
    cal_html = ""
    if cal:
        cal_time = time.strftime("%m-%d %H:%M", time.localtime(cal["ts"]))
        cal_html = (
            f"<p class='muted'>最近官方 /usage 校准：{cal_time} 由 {html.escape(cal['member'])} 记录"
            f"「官方剩余 {cal['official_remaining_pct']}%」{(' - ' + html.escape(cal['note'])) if cal.get('note') else ''}</p>"
        )

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>拼车油表 · 车队实时看板</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; max-width: 860px; margin: 24px auto; padding: 0 16px; background: #f8fafc; color: #0f172a; }}
  h1 {{ font-size: 22px; margin-bottom: 6px; }}
  .summary {{ background: #fff; border: 1px solid #e2e8f0; border-radius: 12px; padding: 16px; margin-bottom: 16px; }}
  .card {{ background: #fff; border: 1px solid #e2e8f0; border-radius: 12px; padding: 16px; margin-bottom: 12px; }}
  .card-head {{ display: flex; justify-content: space-between; align-items: baseline; margin-bottom: 10px; gap: 8px; flex-wrap: wrap; }}
  .muted {{ color: #64748b; font-size: 13px; }}
  .metric {{ margin-bottom: 10px; }}
  .label {{ font-size: 14px; margin-bottom: 4px; }}
  .bar {{ height: 10px; background: #e2e8f0; border-radius: 999px; overflow: hidden; }}
  .fill {{ height: 100%; border-radius: 999px; transition: width .2s; }}
  .tags {{ display: flex; flex-wrap: wrap; gap: 6px; margin-top: 8px; }}
  .tag {{ background: #f1f5f9; color: #334155; font-size: 12px; padding: 2px 8px; border-radius: 999px; }}
  table {{ width: 100%; border-collapse: collapse; background: #fff; border-radius: 12px; overflow: hidden; border: 1px solid #e2e8f0; font-size: 13px; }}
  th, td {{ padding: 8px 10px; border-bottom: 1px solid #f1f5f9; text-align: left; }}
  th {{ background: #f8fafc; color: #475569; }}
</style>
</head>
<body>
  <h1>拼车油表 · 车队实时看板</h1>
  <div class="summary">
    <div><strong>全车近 {int(summary['window_short_hours'])} 小时合计：</strong>{summary['team_short_points']} / {summary['team_short_pool']} 分（{summary['team_short_pct']}%）</div>
    <div style="margin-top:4px;"><strong>全车近 {int(summary['window_long_days'])} 天合计：</strong>{summary['team_long_points']} / {summary['team_long_pool']} 分（{summary['team_long_pct']}%）</div>
    {cal_html}
  </div>
  {''.join(rows_html)}
  <h2 style="font-size:16px;margin-top:24px;">最近 15 次上报记录</h2>
  <table>
    <thead><tr><th>时间</th><th>成员</th><th>模型</th><th>估算积分</th><th>文本增量(字节)</th></tr></thead>
    <tbody>{''.join(recent_html) or '<tr><td colspan="5" class="muted">暂无记录</td></tr>'}</tbody>
  </table>
</body>
</html>
"""


def make_handler(store: QuotaStore):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            # 简洁日志输出
            print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {self.address_string()} {fmt % args}", flush=True)

        def _send_json(self, code: int, data: dict):
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_html(self, code: int, content: str):
            body = content.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _check_auth(self, query_params: dict) -> bool:
            expected = store.config.get("team_token", "")
            if not expected:
                return True
            header_token = self.headers.get("X-Team-Token", "")
            query_token = (query_params.get("token") or [""])[0]
            return header_token == expected or query_token == expected

        def _read_json_body(self) -> dict:
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length <= 0:
                return {}
            raw = self.rfile.read(min(length, 1024 * 1024))
            return json.loads(raw.decode("utf-8"))

        def do_GET(self):
            parsed = urlparse(self.path)
            qs = parse_qs(parsed.query)

            if parsed.path == "/health":
                self._send_json(200, {"ok": True, "ts": time.time()})
                return

            if not self._check_auth(qs):
                self._send_json(401, {"error": "unauthorized: invalid team token"})
                return

            if parsed.path == "/":
                summary = store.get_summary()
                self._send_html(200, render_dashboard_html(summary))
                return

            if parsed.path == "/api/status":
                member = (qs.get("member") or [""])[0]
                self._send_json(200, store.get_summary(current_member=member))
                return

            self._send_json(404, {"error": "not found"})

        def do_POST(self):
            parsed = urlparse(self.path)
            qs = parse_qs(parsed.query)
            if not self._check_auth(qs):
                self._send_json(401, {"error": "unauthorized: invalid team token"})
                return

            try:
                body = self._read_json_body()
            except Exception as e:
                self._send_json(400, {"error": f"invalid json: {e}"})
                return

            if parsed.path == "/api/check":
                member = str(body.get("member") or "unknown").strip()
                model = str(body.get("model") or "").strip()
                self._send_json(200, store.check_member(member, model))
                return

            if parsed.path == "/api/report":
                member = str(body.get("member") or "unknown").strip()
                model = str(body.get("model") or "unknown").strip()
                chars_delta = int(body.get("chars_delta") or 0)
                conversation_id = str(body.get("conversation_id") or "")
                points = body.get("points")
                res = store.record_usage(
                    member=member,
                    model=model,
                    chars_delta=chars_delta,
                    conversation_id=conversation_id,
                    points=points,
                )
                res["summary"] = store.get_summary(current_member=member)
                self._send_json(200, res)
                return

            if parsed.path == "/api/calibrate":
                member = str(body.get("member") or "unknown").strip()
                pct = float(body.get("official_remaining_pct", 100.0))
                note = str(body.get("note") or "")
                res = store.record_calibration(member, pct, note)
                self._send_json(200, res)
                return

            self._send_json(404, {"error": "not found"})

    return Handler


def load_config(path: str) -> dict:
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    if path and os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            user_cfg = json.load(f)
        cfg.update(user_cfg)
    return cfg


def main():
    parser = argparse.ArgumentParser(description="车队共享额度记账服务端")
    parser.add_argument(
        "-c",
        "--config",
        default="server_config.json",
        help="配置文件路径（默认 server_config.json）",
    )
    args = parser.parse_args()

    cfg = load_config(args.config)
    store = QuotaStore(cfg)
    server = ThreadingHTTPServer((cfg["host"], int(cfg["port"])), make_handler(store))
    print(
        f"车队额度记账服务已启动: http://{cfg['host']}:{cfg['port']} "
        f"(数据库: {cfg['db_path']})",
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n服务已停止", flush=True)
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
