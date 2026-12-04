#!/usr/bin/env python3
"""
拼车油表 (Carpool Meter) - 服务端与远程管理后台
- 纯 Python 3 标准库（http.server + sqlite3 + hmac + hashlib），零第三方依赖
- 客户端插件使用 X-Team-Token 鉴权（/api/check, /api/report, /api/status, /api/calibrate）
- Web 管理后台使用账号密码登录 + HMAC-SHA256 签名 HttpOnly Session Cookie
- 支持在后台可视化分配成员额度、增删成员、调整模型权重、一键重置计数、修改密码，实时热生效并原子落盘
"""

import argparse
import base64
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import threading
import time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
WEB_INDEX_PATH = os.path.join(BASE_DIR, "web", "index.html")

DEFAULT_CONFIG = {
    "host": "0.0.0.0",
    "port": 18765,
    "team_token": "change-me-to-a-strong-secret",
    "admin_username": "admin",
    "admin_password": "change-me-admin-pass",
    "session_secret": "",
    "session_ttl_hours": 168,
    "db_path": "carpool_meter.db",
    "enable_short_window_limit": False,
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
        "member-a": {"display_name": "车主(我)", "short_limit": 333.0, "long_limit": 3333.0},
        "member-b": {"display_name": "队友B", "short_limit": 333.0, "long_limit": 3333.0},
        "member-c": {"display_name": "队友C", "short_limit": 333.0, "long_limit": 3333.0},
    },
}


def hash_password(raw_password: str, salt: str = None) -> str:
    """使用 PBKDF2-HMAC-SHA256 哈希管理员密码"""
    if salt is None:
        salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", raw_password.encode("utf-8"), salt.encode("utf-8"), 120000)
    return f"pbkdf2${salt}${dk.hex()}"


def verify_password(raw_password: str, stored_value: str) -> bool:
    if not stored_value:
        return False
    if stored_value.startswith("pbkdf2$"):
        parts = stored_value.split("$")
        if len(parts) != 3:
            return False
        _, salt, expected_hex = parts
        dk = hashlib.pbkdf2_hmac("sha256", raw_password.encode("utf-8"), salt.encode("utf-8"), 120000)
        return hmac.compare_digest(dk.hex(), expected_hex)
    if stored_value.startswith("sha256:"):
        digest = hashlib.sha256(raw_password.encode("utf-8")).hexdigest()
        return hmac.compare_digest(digest, stored_value[7:])
    return hmac.compare_digest(raw_password, stored_value)


class LoginRateLimiter:
    """简单内存防暴力破解限流：单 IP 连续失败超过阈值后锁定"""

    def __init__(self, max_attempts: int = 8, lock_seconds: int = 300):
        self.max_attempts = max_attempts
        self.lock_seconds = lock_seconds
        self.lock = threading.Lock()
        self.records = {}  # ip -> {"fails": int, "locked_until": float}

    def check_blocked(self, ip: str) -> int:
        now = time.time()
        with self.lock:
            rec = self.records.get(ip)
            if not rec:
                return 0
            remain = int(rec.get("locked_until", 0) - now)
            if remain > 0:
                return remain
            if rec.get("locked_until", 0) > 0:
                self.records.pop(ip, None)
            return 0

    def record_failure(self, ip: str):
        now = time.time()
        with self.lock:
            rec = self.records.setdefault(ip, {"fails": 0, "locked_until": 0.0})
            rec["fails"] += 1
            if rec["fails"] >= self.max_attempts:
                rec["locked_until"] = now + self.lock_seconds

    def record_success(self, ip: str):
        with self.lock:
            self.records.pop(ip, None)


class QuotaStore:
    def __init__(self, config: dict, config_path: str = ""):
        self.config = config
        self.config_path = config_path
        self.lock = threading.Lock()
        if not self.config.get("session_secret"):
            # 若未配置 session_secret，则基于 team_token + admin_password 派生稳定密钥或随机生成
            self.config["session_secret"] = secrets.token_hex(32)
            if self.config_path and os.path.exists(self.config_path):
                try:
                    self._save_config_unlocked()
                except Exception:
                    pass
        self.db_path = self.config["db_path"]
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
                conn.execute("CREATE INDEX IF NOT EXISTS idx_usage_ts ON usage_events(ts)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_usage_member_ts ON usage_events(member, ts)")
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

    def _save_config_unlocked(self):
        if not self.config_path:
            return
        tmp_path = f"{self.config_path}.tmp.{os.getpid()}"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(self.config, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, self.config_path)

    def create_session_token(self, username: str) -> str:
        ttl = float(self.config.get("session_ttl_hours", 168)) * 3600
        exp = int(time.time() + ttl)
        payload = json.dumps({"u": username, "exp": exp}, separators=(",", ":")).encode("utf-8")
        b64 = base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")
        secret = str(self.config.get("session_secret", "")).encode("utf-8")
        sig = hmac.new(secret, b64.encode("ascii"), hashlib.sha256).hexdigest()
        return f"{b64}.{sig}"

    def verify_session_token(self, token: str):
        if not token or "." not in token:
            return None
        try:
            b64, sig = token.split(".", 1)
            secret = str(self.config.get("session_secret", "")).encode("utf-8")
            expected = hmac.new(secret, b64.encode("ascii"), hashlib.sha256).hexdigest()
            if not hmac.compare_digest(sig, expected):
                return None
            padded = b64 + "=" * (-len(b64) % 4)
            data = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
            if int(data.get("exp", 0)) < int(time.time()):
                return None
            username = str(data.get("u") or "")
            if username != str(self.config.get("admin_username", "admin")):
                return None
            return username
        except Exception:
            return None

    def verify_admin_login(self, username: str, password: str) -> bool:
        expected_user = str(self.config.get("admin_username", "admin"))
        stored_pass = str(self.config.get("admin_password", ""))
        return hmac.compare_digest(username, expected_user) and verify_password(password, stored_pass)

    def get_public_config(self) -> dict:
        with self.lock:
            return {
                "admin_username": self.config.get("admin_username", "admin"),
                "team_token": self.config.get("team_token", ""),
                "enable_short_window_limit": bool(self.config.get("enable_short_window_limit", False)),
                "window_short_hours": float(self.config.get("window_short_hours", 5)),
                "window_long_days": float(self.config.get("window_long_days", 7)),
                "total_short_pool": float(self.config.get("total_short_pool", 1000.0)),
                "total_long_pool": float(self.config.get("total_long_pool", 10000.0)),
                "default_short_limit": float(self.config.get("default_short_limit", 333.0)),
                "default_long_limit": float(self.config.get("default_long_limit", 3333.0)),
                "allow_light_models_over_quota": bool(self.config.get("allow_light_models_over_quota", True)),
                "light_model_keywords": list(self.config.get("light_model_keywords", [])),
                "model_weights": list(self.config.get("model_weights", [])),
                "default_model_weight": float(self.config.get("default_model_weight", 3.0)),
                "chars_per_point": float(self.config.get("chars_per_point", 4000.0)),
                "members": json.loads(json.dumps(self.config.get("members", {}))),
                "using_default_password": self.config.get("admin_password") == "change-me-admin-pass",
            }

    def update_members(self, members_dict: dict) -> dict:
        cleaned = {}
        for raw_id, info in members_dict.items():
            mid = str(raw_id).strip()
            if not mid:
                continue
            if len(mid) > 48:
                raise ValueError("成员 ID 长度不能超过 48 个字符")
            display_name = str(info.get("display_name") or mid).strip()[:32]
            short_limit = max(1.0, round(float(info.get("short_limit", 333.0)), 1))
            long_limit = max(1.0, round(float(info.get("long_limit", 3333.0)), 1))
            cleaned[mid] = {
                "display_name": display_name,
                "short_limit": short_limit,
                "long_limit": long_limit,
            }
        if not cleaned:
            raise ValueError("至少需要保留 1 位成员")

        with self.lock:
            self.config["members"] = cleaned
            self._save_config_unlocked()
        return self.get_public_config()

    def update_settings(self, payload: dict) -> dict:
        with self.lock:
            if "enable_short_window_limit" in payload:
                self.config["enable_short_window_limit"] = bool(payload["enable_short_window_limit"])
            if "total_short_pool" in payload:
                self.config["total_short_pool"] = max(1.0, round(float(payload["total_short_pool"]), 1))
            if "total_long_pool" in payload:
                self.config["total_long_pool"] = max(1.0, round(float(payload["total_long_pool"]), 1))
            if "window_short_hours" in payload:
                self.config["window_short_hours"] = max(0.5, round(float(payload["window_short_hours"]), 1))
            if "window_long_days" in payload:
                self.config["window_long_days"] = max(1.0, round(float(payload["window_long_days"]), 1))
            if "allow_light_models_over_quota" in payload:
                self.config["allow_light_models_over_quota"] = bool(payload["allow_light_models_over_quota"])
            if "team_token" in payload and str(payload["team_token"]).strip():
                self.config["team_token"] = str(payload["team_token"]).strip()
            if "default_model_weight" in payload:
                self.config["default_model_weight"] = max(0.1, round(float(payload["default_model_weight"]), 2))
            if "chars_per_point" in payload:
                self.config["chars_per_point"] = max(100.0, round(float(payload["chars_per_point"]), 1))
            if "light_model_keywords" in payload and isinstance(payload["light_model_keywords"], list):
                self.config["light_model_keywords"] = [
                    str(x).strip() for x in payload["light_model_keywords"] if str(x).strip()
                ]
            if "model_weights" in payload and isinstance(payload["model_weights"], list):
                weights = []
                for item in payload["model_weights"]:
                    kw = str(item.get("keyword") or "").strip()
                    if kw:
                        weights.append({"keyword": kw, "weight": max(0.1, round(float(item.get("weight", 1.0)), 2))})
                if weights:
                    self.config["model_weights"] = weights
            self._save_config_unlocked()
        return self.get_public_config()

    def update_admin_credentials(self, current_password: str, new_username: str, new_password: str):
        with self.lock:
            stored = str(self.config.get("admin_password", ""))
            if not verify_password(current_password, stored):
                raise PermissionError("当前密码不正确")
            uname = str(new_username or self.config.get("admin_username", "admin")).strip()
            if not uname or len(uname) > 32:
                raise ValueError("用户名不能为空且不超过 32 位")
            if new_password and len(new_password) < 6:
                raise ValueError("新密码长度至少 6 位")
            self.config["admin_username"] = uname
            if new_password:
                self.config["admin_password"] = hash_password(new_password)
            # 轮换 session_secret 使旧登录态失效
            self.config["session_secret"] = secrets.token_hex(32)
            self._save_config_unlocked()
            return uname

    def reset_member_usage(self, member: str, scope: str = "short") -> int:
        now = time.time()
        short_cutoff = now - float(self.config.get("window_short_hours", 5)) * 3600
        long_cutoff = now - float(self.config.get("window_long_days", 7)) * 86400
        with self.lock:
            conn = self._connect()
            try:
                if scope == "all":
                    cur = conn.execute("DELETE FROM usage_events WHERE member = ?", (member,))
                elif scope == "long":
                    cur = conn.execute("DELETE FROM usage_events WHERE member = ? AND ts >= ?", (member, long_cutoff))
                else:
                    cur = conn.execute("DELETE FROM usage_events WHERE member = ? AND ts >= ?", (member, short_cutoff))
                conn.commit()
                return cur.rowcount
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
        return any(kw.lower() in lowered for kw in self.config.get("light_model_keywords", []))

    def get_member_limits(self, member: str) -> dict:
        members = self.config.get("members", {})
        info = members.get(member, {})
        return {
            "display_name": info.get("display_name", member),
            "short_limit": float(info.get("short_limit", self.config.get("default_short_limit", 333.0))),
            "long_limit": float(info.get("long_limit", self.config.get("default_long_limit", 3333.0))),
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
        pts = round(float(points), 2) if points is not None else self.calc_points(model, chars_delta)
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

    def get_summary(self, current_member: str = "", recent_limit: int = 30) -> dict:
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
                    SELECT member, SUM(points) AS total_points, COUNT(*) AS calls, MAX(ts) AS last_ts
                    FROM usage_events WHERE ts >= ? GROUP BY member
                    """,
                    (short_cutoff,),
                ).fetchall()

                long_rows = conn.execute(
                    """
                    SELECT member, SUM(points) AS total_points, COUNT(*) AS calls, MAX(ts) AS last_ts
                    FROM usage_events WHERE ts >= ? GROUP BY member
                    """,
                    (long_cutoff,),
                ).fetchall()

                model_rows = conn.execute(
                    """
                    SELECT member, model, COUNT(*) AS calls, SUM(points) AS points
                    FROM usage_events WHERE ts >= ? GROUP BY member, model ORDER BY points DESC
                    """,
                    (short_cutoff,),
                ).fetchall()

                recent_rows = conn.execute(
                    """
                    SELECT id, ts, member, model, points, chars_delta
                    FROM usage_events ORDER BY ts DESC LIMIT ?
                    """,
                    (int(recent_limit),),
                ).fetchall()

                cal_rows = conn.execute(
                    """
                    SELECT ts, member, official_remaining_pct, note
                    FROM calibration_snapshots ORDER BY ts DESC LIMIT 5
                    """
                ).fetchall()
            finally:
                conn.close()

        short_map = {r["member"]: dict(r) for r in short_rows}
        long_map = {r["member"]: dict(r) for r in long_rows}
        models_by_member = {}
        for r in model_rows:
            models_by_member.setdefault(r["member"], []).append(
                {"model": r["model"], "calls": int(r["calls"]), "points": round(float(r["points"]), 2)}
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
        calibrations = [dict(r) for r in cal_rows]

        return {
            "now": now,
            "enable_short_window_limit": bool(self.config.get("enable_short_window_limit", False)),
            "window_short_hours": short_hours,
            "window_long_days": long_days,
            "team_short_points": round(team_short_points, 2),
            "team_short_pool": total_short_pool,
            "team_short_pct": round(
                (team_short_points / total_short_pool * 100.0) if total_short_pool > 0 else 0.0, 1
            ),
            "team_long_points": round(team_long_points, 2),
            "team_long_pool": total_long_pool,
            "team_long_pct": round(
                (team_long_points / total_long_pool * 100.0) if total_long_pool > 0 else 0.0, 1
            ),
            "members": members_summary,
            "recent": [dict(r) for r in recent_rows],
            "latest_calibration": calibrations[0] if calibrations else None,
            "calibrations": calibrations,
        }

    def check_member(self, member: str, model_name: str = "") -> dict:
        summary = self.get_summary(current_member=member)
        me = next((m for m in summary["members"] if m["member"] == member), None)
        if not me:
            return {"allowed": True, "warning": "", "reason": "", "summary": summary}

        is_light = self.is_light_model(model_name)
        allow_light = bool(self.config.get("allow_light_models_over_quota", True))
        short_enabled = bool(self.config.get("enable_short_window_limit", False))
        exceeded_short = short_enabled and (me["short_points"] >= me["short_limit"])
        exceeded_long = me["long_points"] >= me["long_limit"]

        if exceeded_short or exceeded_long:
            if is_light and allow_light:
                scope_desc = (
                    f"5h {me['short_pct']}% / 7d {me['long_pct']}%"
                    if short_enabled
                    else f"7d {me['long_pct']}%"
                )
                return {
                    "allowed": True,
                    "warning": (
                        f"你的配额已达上限（{scope_desc}），"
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
        if short_enabled and me["short_pct"] >= 80.0:
            warning = f"提醒：你本轮 {int(summary['window_short_hours'])}h 配额已用 {me['short_pct']}%（{me['short_points']}/{me['short_limit']}），建议简单任务切 Flash。"
        elif me["long_pct"] >= 80.0:
            warning = f"提醒：你本周 {int(summary['window_long_days'])}d 配额已用 {me['long_pct']}%（{me['long_points']}/{me['long_limit']}），建议简单任务切 Flash。"

        return {"allowed": True, "warning": warning, "reason": "", "summary": summary, "me": me}


def load_web_index() -> str:
    if os.path.isfile(WEB_INDEX_PATH):
        with open(WEB_INDEX_PATH, "r", encoding="utf-8") as f:
            return f.read()
    return "<h1>Carpool Meter UI not found (missing server/web/index.html)</h1>"


def make_handler(store: QuotaStore, rate_limiter: LoginRateLimiter):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {self.address_string()} {fmt % args}", flush=True)

        def _client_ip(self) -> str:
            fwd = self.headers.get("X-Forwarded-For", "").split(",")[0].strip()
            return fwd or self.client_address[0]

        def _send_json(self, code: int, data: dict, extra_headers: list = None):
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (extra_headers or []):
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _send_html(self, code: int, content: str):
            body = content.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(body)

        def _get_admin_user(self):
            raw_cookie = self.headers.get("Cookie", "")
            if not raw_cookie:
                return None
            c = SimpleCookie()
            try:
                c.load(raw_cookie)
            except Exception:
                return None
            morsel = c.get("cm_session")
            if not morsel:
                return None
            return store.verify_session_token(morsel.value)

        def _check_team_auth(self, query_params: dict) -> bool:
            if self._get_admin_user():
                return True
            expected = store.config.get("team_token", "")
            if not expected:
                return True
            header_token = self.headers.get("X-Team-Token", "")
            query_token = (query_params.get("token") or [""])[0]
            return hmac.compare_digest(header_token, expected) or hmac.compare_digest(query_token, expected)

        def _make_cookie_header(self, token: str, clear: bool = False) -> tuple:
            if clear:
                return ("Set-Cookie", "cm_session=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0")
            max_age = int(float(store.config.get("session_ttl_hours", 168)) * 3600)
            secure = "; Secure" if self.headers.get("X-Forwarded-Proto", "").lower() == "https" else ""
            return ("Set-Cookie", f"cm_session={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age={max_age}{secure}")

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

            if parsed.path in ("/", "/admin", "/login"):
                self._send_html(200, load_web_index())
                return

            if parsed.path == "/api/auth/me":
                user = self._get_admin_user()
                self._send_json(200, {"authenticated": bool(user), "username": user or ""})
                return

            if parsed.path == "/api/admin/config":
                if not self._get_admin_user():
                    self._send_json(401, {"error": "请先登录管理后台"})
                    return
                self._send_json(200, store.get_public_config())
                return

            if parsed.path == "/api/admin/overview":
                if not self._get_admin_user():
                    self._send_json(401, {"error": "请先登录管理后台"})
                    return
                self._send_json(
                    200,
                    {
                        "summary": store.get_summary(recent_limit=30),
                        "config": store.get_public_config(),
                    },
                )
                return

            if parsed.path == "/api/status":
                if not self._check_team_auth(qs):
                    self._send_json(401, {"error": "unauthorized: invalid team token"})
                    return
                member = (qs.get("member") or [""])[0]
                self._send_json(200, store.get_summary(current_member=member))
                return

            self._send_json(404, {"error": "not found"})

        def do_POST(self):
            parsed = urlparse(self.path)
            qs = parse_qs(parsed.query)

            try:
                body = self._read_json_body()
            except Exception as e:
                self._send_json(400, {"error": f"invalid json: {e}"})
                return

            # 管理员登录/登出接口
            if parsed.path == "/api/auth/login":
                ip = self._client_ip()
                blocked_sec = rate_limiter.check_blocked(ip)
                if blocked_sec > 0:
                    self._send_json(429, {"error": f"尝试次数过多，请 {blocked_sec} 秒后再试"})
                    return
                username = str(body.get("username") or "").strip()
                password = str(body.get("password") or "")
                if not store.verify_admin_login(username, password):
                    rate_limiter.record_failure(ip)
                    self._send_json(401, {"error": "账号或密码错误"})
                    return
                rate_limiter.record_success(ip)
                tok = store.create_session_token(username)
                self._send_json(
                    200,
                    {"ok": True, "username": username},
                    extra_headers=[self._make_cookie_header(tok)],
                )
                return

            if parsed.path == "/api/auth/logout":
                self._send_json(200, {"ok": True}, extra_headers=[self._make_cookie_header("", clear=True)])
                return

            # 管理员管理接口（必须登录态）
            if parsed.path.startswith("/api/admin/"):
                admin_user = self._get_admin_user()
                if not admin_user:
                    self._send_json(401, {"error": "登录已过期，请重新登录"})
                    return

                try:
                    if parsed.path == "/api/admin/members":
                        members = body.get("members")
                        if not isinstance(members, dict):
                            raise ValueError("members 字段格式错误")
                        cfg = store.update_members(members)
                        self._send_json(200, {"ok": True, "config": cfg, "summary": store.get_summary()})
                        return

                    if parsed.path == "/api/admin/settings":
                        cfg = store.update_settings(body)
                        self._send_json(200, {"ok": True, "config": cfg, "summary": store.get_summary()})
                        return

                    if parsed.path == "/api/admin/member/reset":
                        member = str(body.get("member") or "").strip()
                        scope = str(body.get("scope") or "short").strip()
                        if not member:
                            raise ValueError("缺少 member 参数")
                        deleted = store.reset_member_usage(member, scope)
                        self._send_json(200, {"ok": True, "deleted": deleted, "summary": store.get_summary()})
                        return

                    if parsed.path == "/api/admin/password":
                        new_user = store.update_admin_credentials(
                            str(body.get("current_password") or ""),
                            str(body.get("new_username") or ""),
                            str(body.get("new_password") or ""),
                        )
                        tok = store.create_session_token(new_user)
                        self._send_json(
                            200,
                            {"ok": True, "username": new_user},
                            extra_headers=[self._make_cookie_header(tok)],
                        )
                        return
                except PermissionError as e:
                    self._send_json(403, {"error": str(e)})
                    return
                except ValueError as e:
                    self._send_json(400, {"error": str(e)})
                    return

                self._send_json(404, {"error": "not found"})
                return

            # 客户端插件与校准接口（Team Token 或管理员均可）
            if not self._check_team_auth(qs):
                self._send_json(401, {"error": "unauthorized: invalid team token"})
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
                member = str(body.get("member") or self._get_admin_user() or "admin").strip()
                pct = float(body.get("official_remaining_pct", 100.0))
                note = str(body.get("note") or "")
                res = store.record_calibration(member, pct, note)
                res["summary"] = store.get_summary()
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
    parser = argparse.ArgumentParser(description="拼车油表 (Carpool Meter) 服务端与管理后台")
    parser.add_argument("-c", "--config", default="server_config.json", help="配置文件路径（默认 server_config.json）")
    parser.add_argument("--hash-password", metavar="PASS", help="生成密码哈希（可直接写入 server_config.json）")
    args = parser.parse_args()

    if args.hash_password:
        print(hash_password(args.hash_password))
        return

    cfg_path = os.path.abspath(args.config) if args.config else ""
    cfg = load_config(cfg_path)
    store = QuotaStore(cfg, config_path=cfg_path)
    limiter = LoginRateLimiter()
    server = ThreadingHTTPServer((cfg["host"], int(cfg["port"])), make_handler(store, limiter))
    print(
        f"拼车油表服务端已启动: http://{cfg['host']}:{cfg['port']} "
        f"(管理后台: http://<你的服务器IP>:{cfg['port']}/ | 数据库: {cfg['db_path']})",
        flush=True,
    )
    if cfg.get("admin_password") == "change-me-admin-pass":
        print("[安全提醒] 当前使用的是默认管理员密码，建议登录后在「安全设置」中立即修改！", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n服务已停止", flush=True)
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
