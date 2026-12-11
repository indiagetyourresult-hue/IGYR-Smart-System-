#!/usr/bin/env python3
"""
IGYR SOC (Cyber Operating Centre) - Standalone Web & API Server
Ready for Render deployment or local run on port 5600.
"""

import hashlib
import hmac
import json
import math
import ssl
import sys
import threading
import time
import urllib.request
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import soc_db
from soc_config import (
    BASE_DIR,
    HOST,
    MAIN_SERVER_URL,
    PORT,
    SOC_ADMIN_USER,
    SOC_PUBLIC_URL,
    SOC_SESSION_SECRET,
)

PUBLIC_DIR = BASE_DIR / "public"
ACTIVE_MAIN_URL = MAIN_SERVER_URL
SOC_START_TIME = time.time()
HEALTH_ROUTES = {"/health", "/api/health", "/healthz", "/ping"}

# SOC login & Super Admin login brute-force protection (3 fails -> 180s lock)
SOC_LOGIN_LOCK = threading.Lock()
SOC_RATE_LIMIT = {}
ADMIN_RATE_LIMIT = {}
SOC_MAX_FAILS = 3
SOC_LOCK_SECONDS = 180


def _sign_token(username: str, ttl_seconds: int = 86400, scope: str = "soc") -> str:
    exp = int(time.time()) + ttl_seconds
    payload = f"{scope}:{username}:{exp}"
    sig = hmac.new(SOC_SESSION_SECRET.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}:{sig}"


def _verify_token(token: str, expected_scope: str = "soc") -> bool:
    if not token or token.count(":") != 3:
        return False
    scope, username, exp_str, sig = token.split(":", 3)
    if scope != expected_scope:
        return False
    try:
        if int(exp_str) < int(time.time()):
            return False
    except ValueError:
        return False
    expected = hmac.new(
        SOC_SESSION_SECRET.encode("utf-8"),
        f"{scope}:{username}:{exp_str}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(sig, expected)


def _probe_main_server(base_url: str) -> dict:
    """Probe the 1st/Main server for live health, latency, security headers, and active locks."""
    clean_url = (base_url or ACTIVE_MAIN_URL).rstrip("/")
    ctx = ssl.create_default_context()
    result = {
        "url": clean_url,
        "https": clean_url.startswith("https://"),
        "online": False,
        "status_code": 0,
        "latency_ms": None,
        "database": "Unknown",
        "uptime_seconds": None,
        "active_locked_ips": [],
        "active_otp_sessions": 0,
        "headers_audit": {
            "no_store_cache": False,
            "cors_enabled": False,
            "hsts": False,
            "cache_control": "",
        },
        "error": "",
    }

    # 1. Probe /api/health
    t0 = time.time()
    try:
        req = urllib.request.Request(f"{clean_url}/api/health", headers={"Cache-Control": "no-store"})
        with urllib.request.urlopen(req, context=ctx, timeout=4) as resp:
            latency = round((time.time() - t0) * 1000, 1)
            raw = resp.read().decode("utf-8", errors="ignore")
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
            data = json.loads(raw) if raw.startswith("{") else {}
            result["online"] = resp.status == 200 and data.get("status") == "online"
            result["status_code"] = resp.status
            result["latency_ms"] = latency
            result["database"] = data.get("database", "Connected")
            cc = hdrs.get("cache-control", "")
            result["headers_audit"] = {
                "no_store_cache": "no-store" in cc.lower(),
                "cors_enabled": bool(hdrs.get("access-control-allow-origin")),
                "hsts": bool(hdrs.get("strict-transport-security")),
                "cache_control": cc or "none",
            }
    except Exception as e:
        result["error"] = str(e)
        return result

    # 2. Probe /api/soc/telemetry for live rate-limiter locks & OTP count
    try:
        t_req = urllib.request.Request(f"{clean_url}/api/soc/telemetry", headers={"Cache-Control": "no-store"})
        with urllib.request.urlopen(t_req, context=ctx, timeout=3) as tresp:
            tdata = json.loads(tresp.read().decode("utf-8", errors="ignore"))
            if tdata.get("ok"):
                result["uptime_seconds"] = tdata.get("uptime_seconds")
                result["active_locked_ips"] = tdata.get("active_locked_ips", [])
                result["active_otp_sessions"] = tdata.get("active_otp_sessions", 0)
    except Exception:
        pass

    return result


class SocRequestHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, directory=None, **kwargs):
        if directory is None:
            directory = str(PUBLIC_DIR)
        super().__init__(*args, directory=directory, **kwargs)

    def end_headers(self):
        buf = b"".join(getattr(self, "_headers_buffer", []))
        if b"Cache-Control:" not in buf:
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
            self.send_header("Pragma", "no-cache")
            self.send_header("Expires", "0")
        super().end_headers()

    def _get_client_ip(self) -> str:
        if hasattr(self, "headers") and self.headers:
            xff = self.headers.get("X-Forwarded-For", "").strip()
            if xff:
                return xff.split(",")[0].strip()
        if hasattr(self, "client_address") and self.client_address:
            return str(self.client_address[0])
        return "unknown"

    def _send_json(self, data: dict, status: int = HTTPStatus.OK) -> None:
        body = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
        self.send_header("Pragma", "no-cache")
        self.send_header("Expires", "0")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-SOC-Token, X-SOC-Admin-Token")
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict:
        try:
            n = int(self.headers.get("Content-Length", 0))
            if n > 0:
                return json.loads(self.rfile.read(n).decode("utf-8"))
        except Exception:
            pass
        return {}

    def _require_auth(self) -> bool:
        token = (self.headers.get("X-SOC-Token") or "").strip()
        if not _verify_token(token, expected_scope="soc"):
            self._send_json({"ok": False, "error": "SOC authentication required."}, status=HTTPStatus.UNAUTHORIZED)
            return False
        return True

    def _require_super_admin(self) -> bool:
        if not self._require_auth():
            return False
        admin_token = (self.headers.get("X-SOC-Admin-Token") or "").strip()
        if not _verify_token(admin_token, expected_scope="super_admin"):
            self._send_json({"ok": False, "error": "Super Admin authentication required."}, status=HTTPStatus.UNAUTHORIZED)
            return False
        return True

    def _build_health_payload(self) -> tuple[dict, int]:
        t0 = time.time()
        db_ok = False
        db_err = ""
        try:
            res = soc_db.query("SELECT 1 as ping;")
            db_ok = bool(res and res[0].get("ping") == 1)
        except Exception as e:
            db_err = str(e)
        db_latency = round((time.time() - t0) * 1000, 1)

        try:
            ctrls = soc_db.get_controls()
        except Exception:
            ctrls = {}

        engine_name = "Local SQLite (Offline-ready)" if getattr(soc_db, "_USE_LOCAL_SQLITE", False) else "Turso (libsql)"
        payload = {
            "ok": db_ok,
            "status": "online" if db_ok else "degraded",
            "service": "IGYR-SOC",
            "soc_url": SOC_PUBLIC_URL,
            "main_target": ACTIVE_MAIN_URL,
            "database": {
                "status": "connected" if db_ok else "error",
                "engine": engine_name,
                "latency_ms": db_latency,
            },
            "controls": {
                "maintenance_mode": bool(ctrls.get("maintenance_mode", False)),
                "maintenance_progress": int(ctrls.get("maintenance_progress", 0) or 0),
                "forgot_password_enabled": bool(ctrls.get("forgot_password_enabled", True)),
            },
            "uptime_seconds": int(time.time() - SOC_START_TIME),
            "timestamp": int(time.time()),
        }
        if db_err:
            payload["database"]["error"] = db_err
        return payload, (HTTPStatus.OK if db_ok else HTTPStatus.SERVICE_UNAVAILABLE)

    def do_OPTIONS(self):
        self.send_response(HTTPStatus.NO_CONTENT)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, HEAD, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-SOC-Token, X-SOC-Admin-Token")
        self.end_headers()

    def do_HEAD(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        if path in HEALTH_ROUTES:
            payload, status = self._build_health_payload()
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
            self.send_header("Pragma", "no-cache")
            self.send_header("Expires", "0")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            return
        super().do_HEAD()

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"

        if path in HEALTH_ROUTES:
            payload, status = self._build_health_payload()
            self._send_json(payload, status=status)
            return

        if path == "/api/soc/admin/overview":
            if not self._require_super_admin():
                return
            try:
                state = soc_db.get_super_admin_state()
                self._send_json({"ok": True, **state})
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
            return

        if path == "/api/soc/overview":
            if not self._require_auth():
                return
            try:
                server_probe = _probe_main_server(ACTIVE_MAIN_URL)
                db_analytics = soc_db.get_database_analytics()
                controls = soc_db.get_controls()
                logs = soc_db.get_security_logs(limit=80)

                # Compute overall security posture score
                sec_audit = db_analytics.get("security_audit", {})
                checks = [
                    {"name": "1st Server Reachable", "passed": bool(server_probe["online"]), "detail": f"{server_probe['latency_ms']} ms" if server_probe["online"] else "Offline / unreachable"},
                    {"name": "Super Admin PBKDF2-SHA256", "passed": bool(sec_audit.get("super_admin_hashed")), "detail": "Salted PBKDF2-SHA256 active"},
                    {"name": "3-Attempt Rate Limit Lockout", "passed": True, "detail": "180s lockout after 3 continuous fails"},
                    {"name": "Anti-Cache no-store Headers", "passed": bool(server_probe["headers_audit"].get("no_store_cache")), "detail": server_probe["headers_audit"].get("cache_control", "-")},
                    {"name": "HTTPS Transport (Production)", "passed": bool(server_probe["https"]), "detail": "TLS active" if server_probe["https"] else "Local HTTP mode"},
                    {"name": "Maintenance Shield Control", "passed": True, "detail": "ON (Portal Protected)" if controls["maintenance_mode"] else "OFF (Normal Traffic)"},
                    {"name": "Forgot Password OTP Gate", "passed": True, "detail": "ON (OTP Active)" if controls["forgot_password_enabled"] else "OFF (Locked by SOC)"},
                ]
                passed_count = sum(1 for c in checks if c["passed"])
                security_score = round((passed_count / len(checks)) * 100)

                self._send_json({
                    "ok": True,
                    "timestamp": int(time.time()),
                    "main_server": server_probe,
                    "database": db_analytics,
                    "controls": controls,
                    "security_checks": checks,
                    "security_score": security_score,
                    "logs": logs,
                })
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
            return

        if path in ("/", "/index"):
            self.path = "/index.html"

        if hasattr(self, "headers") and self.headers:
            for hdr in ("If-Modified-Since", "If-None-Match"):
                if hdr in self.headers:
                    del self.headers[hdr]

        super().do_GET()

    def do_POST(self):
        global ACTIVE_MAIN_URL
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/")
        body = self._read_json()
        client_ip = self._get_client_ip()

        if path == "/api/soc/login":
            now = time.time()
            with SOC_LOGIN_LOCK:
                entry = SOC_RATE_LIMIT.setdefault(client_ip, {"fails": 0, "locked_until": 0.0})
                if entry["locked_until"] > now:
                    rem = max(1, int(math.ceil(entry["locked_until"] - now)))
                    self._send_json({"ok": False, "locked": True, "retry_after": rem, "error": "SOC login locked."}, status=HTTPStatus.TOO_MANY_REQUESTS)
                    return

            uid = str(body.get("uid", "")).strip()
            pw = str(body.get("pw", "")).strip()
            if soc_db.verify_soc_operator(uid, pw):
                with SOC_LOGIN_LOCK:
                    SOC_RATE_LIMIT.pop(client_ip, None)
                soc_db.log_event("SOC_OPERATOR_LOGIN", "INFO", client_ip, uid or SOC_ADMIN_USER, "Authenticated into Cyber Operating Centre")
                self._send_json({"ok": True, "token": _sign_token(uid or SOC_ADMIN_USER), "operator": uid or SOC_ADMIN_USER})
            else:
                with SOC_LOGIN_LOCK:
                    entry = SOC_RATE_LIMIT.setdefault(client_ip, {"fails": 0, "locked_until": 0.0})
                    entry["fails"] += 1
                    if entry["fails"] >= SOC_MAX_FAILS:
                        entry["locked_until"] = time.time() + SOC_LOCK_SECONDS
                        entry["fails"] = 0
                        soc_db.log_event("SOC_LOGIN_LOCKOUT", "HIGH", client_ip, uid, "SOC login locked 180s after 3 failures")
                        self._send_json({"ok": False, "locked": True, "retry_after": SOC_LOCK_SECONDS, "error": "Too many failed attempts."}, status=HTTPStatus.TOO_MANY_REQUESTS)
                        return
                soc_db.log_event("SOC_LOGIN_FAILED", "WARN", client_ip, uid, "Invalid SOC operator credentials")
                self._send_json({"ok": False, "error": "Invalid Operator ID or Password."}, status=HTTPStatus.UNAUTHORIZED)
            return

        if path == "/api/soc/logout":
            self._send_json({"ok": True})
            return

        if not self._require_auth():
            return

        if path == "/api/soc/admin-login":
            now = time.time()
            with SOC_LOGIN_LOCK:
                entry = ADMIN_RATE_LIMIT.setdefault(client_ip, {"fails": 0, "locked_until": 0.0})
                if entry["locked_until"] > now:
                    rem = max(1, int(math.ceil(entry["locked_until"] - now)))
                    self._send_json({"ok": False, "locked": True, "retry_after": rem, "error": f"Admin login locked. Try again in {rem}s."}, status=HTTPStatus.TOO_MANY_REQUESTS)
                    return
                if entry["locked_until"] > 0:
                    entry["locked_until"] = 0.0
                    entry["fails"] = 0

            uid = str(body.get("uid", "") or "").strip()
            pw = str(body.get("pw", "") or "").strip()
            admin_user = soc_db.verify_super_admin(uid, pw)
            if admin_user:
                with SOC_LOGIN_LOCK:
                    ADMIN_RATE_LIMIT.pop(client_ip, None)
                soc_db.log_event("SUPER_ADMIN_SOC_LOGIN", "INFO", client_ip, admin_user.get("id", "igyr"), "Super Admin panel unlocked inside SOC")
                admin_token = _sign_token(admin_user["id"], scope="super_admin")
                self._send_json({"ok": True, "user": admin_user, "admin_token": admin_token})
            else:
                with SOC_LOGIN_LOCK:
                    entry = ADMIN_RATE_LIMIT.setdefault(client_ip, {"fails": 0, "locked_until": 0.0})
                    entry["fails"] += 1
                    if entry["fails"] >= SOC_MAX_FAILS:
                        entry["locked_until"] = time.time() + SOC_LOCK_SECONDS
                        entry["fails"] = 0
                        soc_db.log_event("SUPER_ADMIN_SOC_LOCKOUT", "HIGH", client_ip, uid, "Super Admin login via SOC locked 180s after 3 failures")
                        self._send_json({"ok": False, "locked": True, "retry_after": SOC_LOCK_SECONDS, "error": "Too many failed attempts. Locked for 180s."}, status=HTTPStatus.TOO_MANY_REQUESTS)
                        return
                soc_db.log_event("SUPER_ADMIN_SOC_FAILED", "WARN", client_ip, uid, "Invalid Super Admin credentials inside SOC Admin Login")
                self._send_json({"ok": False, "error": "Invalid Super Admin User ID or Password."}, status=HTTPStatus.UNAUTHORIZED)
            return

        if path == "/api/soc/controls/maintenance":
            enabled = bool(body.get("enabled", False))
            message = str(body.get("message", "") or "")
            progress = body.get("progress")
            controls = soc_db.set_maintenance(enabled, message, progress=progress, actor_ip=client_ip)
            self._send_json({"ok": True, "controls": controls})
            return

        if path == "/api/soc/controls/forgot-password":
            enabled = bool(body.get("enabled", True))
            controls = soc_db.set_forgot_password(enabled, actor_ip=client_ip)
            self._send_json({"ok": True, "controls": controls})
            return

        if path == "/api/soc/controls/block-ip":
            ip = str(body.get("ip", "")).strip()
            if not ip:
                self._send_json({"ok": False, "error": "IP address required."}, status=HTTPStatus.BAD_REQUEST)
                return
            controls = soc_db.update_blocked_ips(ip, block=True, actor_ip=client_ip)
            self._send_json({"ok": True, "controls": controls})
            return

        if path == "/api/soc/controls/unblock-ip":
            ip = str(body.get("ip", "")).strip()
            controls = soc_db.update_blocked_ips(ip, block=False, actor_ip=client_ip)
            self._send_json({"ok": True, "controls": controls})
            return

        if path == "/api/soc/controls/unlock-rate-limit":
            target_ip = str(body.get("ip", "")).strip()
            forwarded = False
            try:
                req = urllib.request.Request(
                    f"{ACTIVE_MAIN_URL}/api/soc/unlock-ip",
                    data=json.dumps({"ip": target_ip}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=3) as resp:
                    forwarded = resp.status == 200
            except Exception:
                forwarded = False
            self._send_json({"ok": True, "forwarded": forwarded, "ip": target_ip or "ALL"})
            return

        if path == "/api/soc/target":
            new_url = str(body.get("url", "")).strip().rstrip("/")
            if new_url.startswith("http://") or new_url.startswith("https://"):
                ACTIVE_MAIN_URL = new_url
                soc_db.log_event("SOC_TARGET_UPDATED", "INFO", client_ip, "SOC", f"Main monitor target set to {ACTIVE_MAIN_URL}")
                self._send_json({"ok": True, "main_server_url": ACTIVE_MAIN_URL})
            else:
                self._send_json({"ok": False, "error": "Valid http:// or https:// URL required."}, status=HTTPStatus.BAD_REQUEST)
            return

        if path == "/api/soc/logs/clear":
            soc_db.clear_security_logs(actor_ip=client_ip)
            self._send_json({"ok": True})
            return

        # Super Admin Module Endpoints (hosted directly inside SOC; require both SOC + Super Admin tokens)
        if path.startswith("/api/soc/admin/"):
            if not self._require_super_admin():
                return
            try:
                if path == "/api/soc/admin/institutes":
                    inst = soc_db.admin_create_institute(
                        name=str(body.get("name", "")),
                        email=str(body.get("email", "")),
                        loc=str(body.get("loc", "")),
                        det=str(body.get("det", "")),
                        actor_ip=client_ip,
                    )
                    self._send_json({"ok": True, "institute": inst})
                    return

                if path == "/api/soc/admin/institutes/reset-password":
                    res_pw = soc_db.admin_reset_institute_password(
                        inst_id=str(body.get("id", "")),
                        new_pw=str(body.get("pw", "")),
                        actor_ip=client_ip,
                    )
                    self._send_json({"ok": True, **res_pw})
                    return

                if path == "/api/soc/admin/institutes/delete":
                    soc_db.admin_delete_institute(inst_id=str(body.get("id", "")), actor_ip=client_ip)
                    self._send_json({"ok": True})
                    return

                if path == "/api/soc/admin/logo":
                    saved = soc_db.admin_save_site_settings({"logo": str(body.get("logo", ""))}, actor_ip=client_ip)
                    self._send_json({"ok": True, "settings": saved})
                    return

                if path == "/api/soc/admin/settings":
                    allowed = ("about_text", "privacy_text", "policies_text", "social_instagram", "social_facebook", "social_linkedin")
                    filtered = {k: str(body.get(k, "")) for k in allowed if k in body}
                    saved = soc_db.admin_save_site_settings(filtered, actor_ip=client_ip)
                    self._send_json({"ok": True, "settings": saved})
                    return
            except ValueError as ve:
                self._send_json({"ok": False, "error": str(ve)}, status=HTTPStatus.BAD_REQUEST)
                return
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
                return

        self._send_json({"ok": False, "error": "Endpoint not found."}, status=HTTPStatus.NOT_FOUND)


class ReuseThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True


def run():
    print("Initializing IGYR SOC (Cyber Operating Centre)...")
    try:
        soc_db.ensure_soc_tables()
    except Exception as e:
        print(f"[SOC DB Notice] {e}")

    httpd = ReuseThreadingHTTPServer((HOST, PORT), SocRequestHandler)
    print("=" * 64)
    print(f"🛡️  IGYR SOC (Cyber Operating Centre) running on http://localhost:{PORT}")
    print(f"📡 Monitoring 1st/Main Server: {ACTIVE_MAIN_URL}")
    print("=" * 64)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        httpd.server_close()


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1].isdigit():
        PORT = int(sys.argv[1])
    run()
