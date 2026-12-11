"""
IGYR SOC (Cyber Operating Centre) - Database Analytics & Control Engine
Connects to shared Turso Cloud DB (with local SQLite fallback for offline localhost testing).
"""

import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import ssl
import threading
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from soc_config import (
    BASE_DIR,
    DB_QUOTA_MB,
    LOCAL_SQLITE_PATH,
    SOC_ADMIN_PASS,
    SOC_ADMIN_USER,
    SUPER_ADMIN_PASS,
    SUPER_ADMIN_USER,
    TURSO_AUTH_TOKEN,
    TURSO_HTTP_URL,
)

_USE_LOCAL_SQLITE = False
_LOCAL_CONN: Optional[sqlite3.Connection] = None
_SQLITE_LOCK = threading.Lock()


def _get_sqlite_path() -> Path:
    if LOCAL_SQLITE_PATH.exists():
        return LOCAL_SQLITE_PATH
    return BASE_DIR / "soc_local.sqlite"


def _get_local_conn() -> sqlite3.Connection:
    global _LOCAL_CONN
    if _LOCAL_CONN is None:
        db_path = _get_sqlite_path()
        _LOCAL_CONN = sqlite3.connect(str(db_path), timeout=20.0, check_same_thread=False)
        _LOCAL_CONN.row_factory = sqlite3.Row
        try:
            _LOCAL_CONN.execute("PRAGMA journal_mode=WAL;")
            _LOCAL_CONN.execute("PRAGMA busy_timeout=15000;")
        except Exception:
            pass
    return _LOCAL_CONN


def _format_arg(val: Any) -> Dict[str, Any]:
    if val is None:
        return {"type": "null"}
    if isinstance(val, bool):
        return {"type": "integer", "value": "1" if val else "0"}
    if isinstance(val, int):
        return {"type": "integer", "value": str(val)}
    if isinstance(val, float):
        return {"type": "float", "value": val}
    return {"type": "text", "value": str(val)}


def _turso_args_to_py(args: List[Dict[str, Any]]) -> List[Any]:
    out = []
    for a in args:
        t = a.get("type")
        v = a.get("value")
        if t == "null" or v is None:
            out.append(None)
        elif t == "integer":
            out.append(int(v))
        elif t == "float":
            out.append(float(v))
        else:
            out.append(v)
    return out


def _py_row_to_turso(row: Any) -> List[Dict[str, Any]]:
    cells = []
    for val in row:
        if val is None:
            cells.append({"type": "null"})
        elif isinstance(val, bool):
            cells.append({"type": "integer", "value": "1" if val else "0"})
        elif isinstance(val, int):
            cells.append({"type": "integer", "value": str(val)})
        elif isinstance(val, float):
            cells.append({"type": "float", "value": val})
        else:
            cells.append({"type": "text", "value": str(val)})
    return cells


def _parse_row(cols: List[str], row: List[Dict[str, Any]]) -> Dict[str, Any]:
    obj = {}
    for i, col_name in enumerate(cols):
        cell = row[i]
        ctype = cell.get("type")
        val = cell.get("value")
        if ctype == "null" or val is None:
            obj[col_name] = None
        elif ctype == "integer":
            obj[col_name] = int(val)
        elif ctype == "float":
            obj[col_name] = float(val)
        else:
            obj[col_name] = val
    return obj


def _execute_sqlite_pipeline(requests_list: List[Dict[str, Any]]) -> Dict[str, Any]:
    with _SQLITE_LOCK:
        conn = _get_local_conn()
        cursor = conn.cursor()
        results = []
        try:
            for req in requests_list:
                if req.get("type") == "execute":
                    stmt = req.get("stmt", {})
                    sql = stmt.get("sql", "").strip()
                    py_args = _turso_args_to_py(stmt.get("args", []))
                    try:
                        cursor.execute(sql, py_args)
                        cols = [{"name": d[0]} for d in cursor.description] if cursor.description else []
                        rows = [_py_row_to_turso(r) for r in cursor.fetchall()] if cursor.description else []
                        results.append({
                            "type": "ok",
                            "response": {
                                "result": {
                                    "cols": cols,
                                    "rows": rows,
                                    "affected_row_count": cursor.rowcount if cursor.rowcount >= 0 else 0,
                                }
                            },
                        })
                    except Exception as e:
                        results.append({"type": "error", "error": str(e)})
                elif req.get("type") == "close":
                    conn.commit()
            conn.commit()
            return {"results": results}
        except Exception:
            conn.rollback()
            raise


def execute_pipeline(requests_list: List[Dict[str, Any]]) -> Dict[str, Any]:
    global _USE_LOCAL_SQLITE
    if not TURSO_AUTH_TOKEN or not TURSO_HTTP_URL:
        _USE_LOCAL_SQLITE = True
        return _execute_sqlite_pipeline(requests_list)

    payload = json.dumps({"requests": requests_list}).encode("utf-8")
    req = urllib.request.Request(
        f"{TURSO_HTTP_URL}/v2/pipeline",
        data=payload,
        headers={
            "Authorization": f"Bearer {TURSO_AUTH_TOKEN}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    ctx = ssl.create_default_context()
    try:
        with urllib.request.urlopen(req, context=ctx, timeout=8) as resp:
            _USE_LOCAL_SQLITE = False
            return json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        err_msg = str(e)
        if any(
            k in err_msg
            for k in (
                "Errno 8",
                "nodename nor servname",
                "timed out",
                "Connection refused",
                "Name or service not known",
                "Temporary failure in name resolution",
                "Network is unreachable",
                "Operation not permitted",
            )
        ):
            _USE_LOCAL_SQLITE = True
            return _execute_sqlite_pipeline(requests_list)
        raise


def query(sql: str, params: Optional[List[Any]] = None) -> List[Dict[str, Any]]:
    stmt: Dict[str, Any] = {"sql": sql}
    if params:
        stmt["args"] = [_format_arg(p) for p in params]
    resp = execute_pipeline([{"type": "execute", "stmt": stmt}, {"type": "close"}])
    results = resp.get("results", [])
    if not results or results[0].get("type") != "ok":
        err = results[0].get("error") if results else "Unknown DB error"
        raise Exception(f"Query error: {err}")
    res = results[0].get("response", {}).get("result", {})
    cols = [c["name"] for c in res.get("cols", [])]
    return [_parse_row(cols, r) for r in res.get("rows", [])]


def execute(sql: str, params: Optional[List[Any]] = None) -> None:
    stmt: Dict[str, Any] = {"sql": sql}
    if params:
        stmt["args"] = [_format_arg(p) for p in params]
    resp = execute_pipeline([{"type": "execute", "stmt": stmt}, {"type": "close"}])
    results = resp.get("results", [])
    if not results or results[0].get("type") != "ok":
        err = results[0].get("error") if results else "Unknown DB error"
        raise Exception(f"Execute error: {err}")


def ensure_soc_tables() -> None:
    statements = [
        """CREATE TABLE IF NOT EXISTS system_config (
            key TEXT PRIMARY KEY,
            value TEXT
        );""",
        """CREATE TABLE IF NOT EXISTS security_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT NOT NULL,
            event_type TEXT NOT NULL,
            severity TEXT NOT NULL,
            ip TEXT,
            user_id TEXT,
            details TEXT
        );""",
    ]
    reqs = [{"type": "execute", "stmt": {"sql": s}} for s in statements] + [{"type": "close"}]
    execute_pipeline(reqs)


def _verify_pbkdf2(stored_pw: str, provided_pw: str) -> bool:
    if not stored_pw:
        return False
    if stored_pw.startswith("pbkdf2:sha256:"):
        try:
            parts = stored_pw.split("$")
            iters = int(parts[0].split(":")[2])
            salt = parts[1]
            expected = parts[2]
            dk = hashlib.pbkdf2_hmac("sha256", provided_pw.encode("utf-8"), salt.encode("utf-8"), iters)
            return hmac.compare_digest(dk.hex(), expected)
        except Exception:
            return False
    return hmac.compare_digest(stored_pw, provided_pw)


def verify_soc_operator(uid: str, pw: str) -> bool:
    clean_uid = (uid or "").strip()
    clean_pw = (pw or "").strip()
    if not clean_uid or not clean_pw:
        return False
    if not hmac.compare_digest(clean_uid.lower(), SOC_ADMIN_USER.lower()):
        return False
    if SOC_ADMIN_PASS:
        return hmac.compare_digest(clean_pw, SOC_ADMIN_PASS)
    # Fallback when SOC_ADMIN_PASS is not set locally: verify against salted PBKDF2 hash in Turso/SQLite users table
    try:
        rows = query("SELECT id, pw, role FROM users WHERE LOWER(id) = LOWER(?) AND role = 'admin';", [clean_uid])
        for row in rows:
            if _verify_pbkdf2(str(row.get("pw") or ""), clean_pw):
                return True
    except Exception:
        pass
    return False


def verify_super_admin(uid: str, pw: str) -> Optional[Dict[str, Any]]:
    """Verify Super Admin credentials for SOC -> Admin Login flow.
    Uses Render env vars (SUPER_ADMIN_USER / SUPER_ADMIN_PASS) when configured,
    or falls back locally to PBKDF2-SHA256 verification against users (role='admin')."""
    clean_uid = (uid or "").strip()
    clean_pw = (pw or "").strip()
    if not clean_uid or not clean_pw:
        return None
    if not hmac.compare_digest(clean_uid.lower(), SUPER_ADMIN_USER.lower()):
        return None

    matched = False
    admin_row: Optional[Dict[str, Any]] = None
    try:
        rows = query("SELECT id, pw, role, name, inst FROM users WHERE LOWER(id) = LOWER(?) AND role = 'admin';", [clean_uid])
        if rows:
            admin_row = rows[0]
    except Exception:
        admin_row = None

    if SUPER_ADMIN_PASS:
        matched = hmac.compare_digest(clean_pw, SUPER_ADMIN_PASS)
    elif admin_row:
        matched = _verify_pbkdf2(str(admin_row.get("pw") or ""), clean_pw)

    if not matched:
        return None
    return {
        "id": (admin_row.get("id") if admin_row else None) or SUPER_ADMIN_USER,
        "role": "admin",
        "name": (admin_row.get("name") if admin_row else None) or "Super Admin",
        "inst": (admin_row.get("inst") if admin_row else None) or "",
    }


def create_admin_handoff_ticket(user_obj: Dict[str, Any], actor_ip: str = "", ttl_seconds: int = 90) -> str:
    """Create a short-lived, single-use handoff ticket in shared Turso/SQLite for opening the Super Admin Dashboard."""
    ensure_soc_tables()
    raw_ticket = secrets.token_urlsafe(32)
    ticket_hash = hashlib.sha256(raw_ticket.encode("utf-8")).hexdigest()
    key = f"soc_admin_ticket_{ticket_hash}"
    now_ts = int(time.time())
    payload = json.dumps({
        "user": user_obj,
        "exp": now_ts + max(30, int(ttl_seconds)),
        "ip": str(actor_ip or ""),
    })

    # Prune expired handoff tickets cleanly before inserting the new one
    try:
        existing = query("SELECT key, value FROM system_config WHERE key LIKE 'soc_admin_ticket_%';")
        for row in existing:
            try:
                parsed = json.loads(row.get("value") or "{}")
                if int(parsed.get("exp", 0)) < now_ts:
                    execute("DELETE FROM system_config WHERE key = ?;", [row["key"]])
            except Exception:
                execute("DELETE FROM system_config WHERE key = ?;", [row["key"]])
    except Exception:
        pass

    execute(
        "INSERT INTO system_config (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value;",
        [key, payload],
    )
    log_event("SUPER_ADMIN_SOC_LOGIN", "INFO", actor_ip, user_obj.get("id", "igyr"), "Super Admin authenticated via SOC Admin Login")
    return raw_ticket


def log_event(event_type: str, severity: str = "INFO", ip: str = "", user_id: str = "", details: str = "") -> None:
    try:
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        execute(
            "INSERT INTO security_logs (timestamp, event_type, severity, ip, user_id, details) VALUES (?, ?, ?, ?, ?, ?);",
            [ts, str(event_type), str(severity), str(ip or ""), str(user_id or ""), str(details or "")[:500]],
        )
    except Exception:
        pass


def get_controls() -> Dict[str, Any]:
    rows = query(
        "SELECT key, value FROM system_config WHERE key IN ('maintenance_mode', 'maintenance_message', 'maintenance_progress', 'forgot_password_enabled', 'blocked_ips');"
    )
    cfg = {r["key"]: (r.get("value") or "") for r in rows}
    try:
        blocked = json.loads(cfg.get("blocked_ips") or "[]")
        if not isinstance(blocked, list):
            blocked = []
    except Exception:
        blocked = []
    try:
        prog = max(0, min(100, int(float(str(cfg.get("maintenance_progress", "0") or "0").strip()))))
    except Exception:
        prog = 0
    return {
        "maintenance_mode": str(cfg.get("maintenance_mode", "0")).strip() == "1",
        "maintenance_message": cfg.get("maintenance_message") or "We are currently performing scheduled maintenance. Please check back shortly.",
        "maintenance_progress": prog,
        "forgot_password_enabled": str(cfg.get("forgot_password_enabled", "1")).strip() != "0",
        "blocked_ips": [str(ip).strip() for ip in blocked if str(ip).strip()],
    }


def set_maintenance(enabled: bool, message: str = "", progress: Any = None, actor_ip: str = "") -> Dict[str, Any]:
    stmts = [
        (
            "INSERT INTO system_config (key, value) VALUES ('maintenance_mode', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value;",
            ["1" if enabled else "0"],
        )
    ]
    if message is not None and message.strip():
        stmts.append(
            (
                "INSERT INTO system_config (key, value) VALUES ('maintenance_message', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value;",
                [message.strip()],
            )
        )
    prog_note = ""
    if progress is not None and str(progress).strip() != "":
        try:
            prog_val = max(0, min(100, int(float(str(progress).strip()))))
            stmts.append(
                (
                    "INSERT INTO system_config (key, value) VALUES ('maintenance_progress', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value;",
                    [str(prog_val)],
                )
            )
            prog_note = f" ({prog_val}%)"
        except Exception:
            pass
    reqs = [{"type": "execute", "stmt": {"sql": s, "args": [_format_arg(a) for a in args]}} for s, args in stmts] + [{"type": "close"}]
    execute_pipeline(reqs)
    state_label = "ENABLED" if enabled else "DISABLED"
    log_event("MAINTENANCE_TOGGLED", "HIGH" if enabled else "INFO", actor_ip, "SOC", f"Main Public Page Maintenance {state_label}{prog_note}")
    return get_controls()


def set_forgot_password(enabled: bool, actor_ip: str = "") -> Dict[str, Any]:
    execute(
        "INSERT INTO system_config (key, value) VALUES ('forgot_password_enabled', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value;",
        ["1" if enabled else "0"],
    )
    state_label = "ENABLED" if enabled else "DISABLED"
    log_event("FORGOT_PW_TOGGLED", "WARN" if not enabled else "INFO", actor_ip, "SOC", f"Forgot Password OTP Portal {state_label}")
    return get_controls()


def update_blocked_ips(ip: str, block: bool = True, actor_ip: str = "") -> Dict[str, Any]:
    target = (ip or "").strip()
    if not target:
        return get_controls()
    controls = get_controls()
    blocked = list(controls["blocked_ips"])
    if block:
        if target not in blocked:
            blocked.append(target)
        log_event("IP_BLOCKED", "HIGH", actor_ip, "SOC", f"Blocked IP: {target}")
    else:
        blocked = [x for x in blocked if x != target]
        log_event("IP_UNBLOCKED", "INFO", actor_ip, "SOC", f"Unblocked IP: {target}")

    execute(
        "INSERT INTO system_config (key, value) VALUES ('blocked_ips', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value;",
        [json.dumps(blocked)],
    )
    return get_controls()


def get_security_logs(limit: int = 80) -> List[Dict[str, Any]]:
    try:
        rows = query(
            f"SELECT id, timestamp, event_type, severity, ip, user_id, details FROM security_logs ORDER BY id DESC LIMIT {int(limit)};"
        )
        return rows
    except Exception:
        return []


def clear_security_logs(actor_ip: str = "") -> None:
    try:
        execute("DELETE FROM security_logs;")
        log_event("SECURITY_LOGS_CLEARED", "INFO", actor_ip, "SOC", "Security audit feed cleared by SOC operator")
    except Exception:
        pass


def _row_bytes(row: Dict[str, Any]) -> int:
    total = 0
    for v in row.values():
        if v is not None:
            total += len(str(v).encode("utf-8"))
    return total


def _safe_extract(results: List[Dict[str, Any]], idx: int) -> List[Dict[str, Any]]:
    if idx < len(results) and results[idx].get("type") == "ok":
        res = results[idx].get("response", {}).get("result", {})
        cols = [c["name"] for c in res.get("cols", [])]
        return [_parse_row(cols, r) for r in res.get("rows", [])]
    return []


def get_database_analytics() -> Dict[str, Any]:
    """Compute total DB usage, table-by-table storage, institute-wise storage, and security password audit."""
    table_specs = [
        ("system_config", "System Config & Settings", "SELECT key, value FROM system_config;"),
        ("users", "User Accounts & Credentials", "SELECT id, pw, role, name, inst, email FROM users;"),
        ("institutes", "Registered Institutes", "SELECT id, name, loc, det, email, logo FROM institutes;"),
        ("classes", "Academic Classes", "SELECT inst, name FROM classes;"),
        ("subjects", "Subjects & Pay Rates", "SELECT inst, name, cls, teacher, fee, type, perClassRate FROM subjects;"),
        ("students", "Student Profiles & Photos", "SELECT uid, inst, name, cls, feeType, fee, joinDate, email, phone, addr, photo, done, last_pw_reset, optSubs, isMonitor FROM students;"),
        ("attendance", "Student Attendance", "SELECT inst, uid, cls, date, p, sub FROM attendance;"),
        ("payments", "Fee Payments", "SELECT id, inst, uid, amt, date FROM payments;"),
        ("fee_bills", "Monthly Fee Bills", "SELECT id, inst, uid, date, month, year, debit, credit, due FROM fee_bills;"),
        ("timetables", "Weekly Timetables", "SELECT inst, cls, day, time, sub FROM timetables;"),
        ("materials", "Study Materials & Files", "SELECT inst, cls, title, name, data FROM materials;"),
        ("announcements", "Notice Board", "SELECT id, inst, text, date FROM announcements;"),
        ("exams", "Online Exams", "SELECT id, inst, cls, title, qs, open FROM exams;"),
        ("results", "Exam Results", "SELECT inst, exam, uid, score, total FROM results;"),
        ("teacher_attendance", "Faculty Attendance", "SELECT id, inst, teacher, sub, cls, day, time, date, status, monitor FROM teacher_attendance;"),
        ("security_logs", "SOC Security Audit Logs", "SELECT id, timestamp, event_type, severity, ip, user_id, details FROM security_logs;"),
    ]

    pragma_sqls = [
        "PRAGMA page_size;",
        "PRAGMA page_count;",
        "PRAGMA freelist_count;",
    ]
    reqs = (
        [{"type": "execute", "stmt": {"sql": sql}} for _, _, sql in table_specs]
        + [{"type": "execute", "stmt": {"sql": psql}} for psql in pragma_sqls]
        + [{"type": "close"}]
    )
    resp = execute_pipeline(reqs)
    results = resp.get("results", [])

    p_base = len(table_specs)
    ps_rows = _safe_extract(results, p_base)
    pc_rows = _safe_extract(results, p_base + 1)
    fc_rows = _safe_extract(results, p_base + 2)
    page_size = int(ps_rows[0].get("page_size") or 0) if ps_rows else 0
    page_count = int(pc_rows[0].get("page_count") or 0) if pc_rows else 0
    freelist_count = int(fc_rows[0].get("freelist_count") or 0) if fc_rows else 0
    allocated_bytes = page_size * page_count
    active_engine_bytes = page_size * max(0, page_count - freelist_count)

    tables_summary = []
    all_rows_by_table: Dict[str, List[Dict[str, Any]]] = {}
    total_rows = 0
    total_bytes = 0

    for idx, (tname, label, _) in enumerate(table_specs):
        rows = _safe_extract(results, idx)
        all_rows_by_table[tname] = rows
        t_bytes = sum(_row_bytes(r) for r in rows)
        t_count = len(rows)
        total_rows += t_count
        total_bytes += t_bytes
        tables_summary.append({
            "table": tname,
            "label": label,
            "rows": t_count,
            "bytes": t_bytes,
            "avg_bytes": round(t_bytes / t_count, 1) if t_count else 0,
        })

    tables_summary.sort(key=lambda x: x["bytes"], reverse=True)

    # Password & Security Posture Audit
    users_rows = all_rows_by_table.get("users", [])
    hashed_count = sum(1 for u in users_rows if str(u.get("pw") or "").startswith("pbkdf2:sha256:"))
    plain_count = len(users_rows) - hashed_count
    role_counts = {}
    for u in users_rows:
        r = str(u.get("role") or "unknown")
        role_counts[r] = role_counts.get(r, 0) + 1

    monitors_count = sum(1 for s in all_rows_by_table.get("students", []) if int(s.get("isMonitor") or 0) == 1)

    # Institute-Wise Database Breakdown
    inst_map: Dict[str, Dict[str, Any]] = {}
    for ins in all_rows_by_table.get("institutes", []):
        iid = str(ins.get("id") or "").strip()
        if not iid:
            continue
        logo_bytes = len(str(ins.get("logo") or "").encode("utf-8"))
        inst_map[iid.lower()] = {
            "id": iid,
            "name": ins.get("name") or iid,
            "loc": ins.get("loc") or "-",
            "email": ins.get("email") or "-",
            "students": 0,
            "teachers": 0,
            "classes": 0,
            "subjects": 0,
            "attendance": 0,
            "teacher_attendance": 0,
            "payments": 0,
            "fee_bills": 0,
            "materials": 0,
            "announcements": 0,
            "exams": 0,
            "results": 0,
            "timetables": 0,
            "total_records": 1,
            "photo_bytes": 0,
            "material_bytes": 0,
            "logo_bytes": logo_bytes,
            "total_bytes": _row_bytes(ins),
        }

    def _add_to_inst(inst_val: Any, field: str, row: Dict[str, Any], extra_col: Optional[str] = None, extra_field: Optional[str] = None) -> None:
        key = str(inst_val or "").strip().lower()
        if not key or key not in inst_map:
            return
        entry = inst_map[key]
        if field:
            entry[field] = entry.get(field, 0) + 1
        entry["total_records"] += 1
        entry["total_bytes"] += _row_bytes(row)
        if extra_col and extra_field:
            entry[extra_field] += len(str(row.get(extra_col) or "").encode("utf-8"))

    for u in users_rows:
        if u.get("role") == "teacher":
            _add_to_inst(u.get("inst"), "teachers", u)
        elif u.get("role") in ("institute", "student"):
            _add_to_inst(u.get("inst"), "", u)

    for c in all_rows_by_table.get("classes", []):
        _add_to_inst(c.get("inst"), "classes", c)
    for s in all_rows_by_table.get("subjects", []):
        _add_to_inst(s.get("inst"), "subjects", s)
    for st in all_rows_by_table.get("students", []):
        _add_to_inst(st.get("inst"), "students", st, extra_col="photo", extra_field="photo_bytes")
    for a in all_rows_by_table.get("attendance", []):
        _add_to_inst(a.get("inst"), "attendance", a)
    for p in all_rows_by_table.get("payments", []):
        _add_to_inst(p.get("inst"), "payments", p)
    for b in all_rows_by_table.get("fee_bills", []):
        _add_to_inst(b.get("inst"), "fee_bills", b)
    for t in all_rows_by_table.get("timetables", []):
        _add_to_inst(t.get("inst"), "timetables", t)
    for m in all_rows_by_table.get("materials", []):
        _add_to_inst(m.get("inst"), "materials", m, extra_col="data", extra_field="material_bytes")
    for an in all_rows_by_table.get("announcements", []):
        _add_to_inst(an.get("inst"), "announcements", an)
    for ex in all_rows_by_table.get("exams", []):
        _add_to_inst(ex.get("inst"), "exams", ex)
    for res_row in all_rows_by_table.get("results", []):
        _add_to_inst(res_row.get("inst"), "results", res_row)
    for ta in all_rows_by_table.get("teacher_attendance", []):
        _add_to_inst(ta.get("inst"), "teacher_attendance", ta)

    inst_list = list(inst_map.values())
    for item in inst_list:
        item["share_percent"] = round((item["total_bytes"] / total_bytes * 100.0), 2) if total_bytes > 0 else 0.0
    inst_list.sort(key=lambda x: x["total_bytes"], reverse=True)

    # Local SQLite disk file size if active
    sqlite_file = _get_sqlite_path()
    local_file_bytes = sqlite_file.stat().st_size if sqlite_file.exists() else 0

    effective_used_bytes = allocated_bytes if allocated_bytes > 0 else total_bytes
    quota_bytes = max(1.0, DB_QUOTA_MB * 1024 * 1024)
    used_mb = effective_used_bytes / (1024.0 * 1024.0)
    payload_mb = total_bytes / (1024.0 * 1024.0)
    quota_gb = round(DB_QUOTA_MB / 1024.0, 2)
    remaining_mb = max(0.0, DB_QUOTA_MB - used_mb)
    usage_percent = min(100.0, round((effective_used_bytes / quota_bytes) * 100.0, 4))

    return {
        "db_engine": "Local SQLite (Offline-ready)" if _USE_LOCAL_SQLITE else "Turso Cloud (libSQL)",
        "total_tables": len(table_specs),
        "total_rows": total_rows,
        "total_bytes": total_bytes,
        "allocated_bytes": allocated_bytes,
        "active_engine_bytes": active_engine_bytes,
        "effective_used_bytes": effective_used_bytes,
        "used_mb": round(used_mb, 4),
        "payload_mb": round(payload_mb, 4),
        "quota_mb": DB_QUOTA_MB,
        "quota_gb": quota_gb,
        "remaining_mb": round(remaining_mb, 2),
        "usage_percent": usage_percent,
        "local_file_bytes": local_file_bytes,
        "total_institutes": len(inst_list),
        "tables": tables_summary,
        "institutes": inst_list,
        "security_audit": {
            "total_users": len(users_rows),
            "hashed_passwords": hashed_count,
            "plain_passwords": plain_count,
            "super_admin_hashed": any(
                u.get("id") == "igyr" and str(u.get("pw") or "").startswith("pbkdf2:sha256:")
                for u in users_rows
            ),
            "role_counts": role_counts,
            "active_monitors": monitors_count,
        },
    }


DEFAULT_SITE_TEXTS = {
    "about_text": "IGYR Smart Platform is an all-in-one digital management portal for educational institutes, faculty members, and students.",
    "privacy_text": "Data is stored securely for institute operations and session authentication. We do not sell or share personal records with unauthorized third parties.",
    "policies_text": "Use this portal strictly for authorized educational and institute management activities, and keep your login credentials confidential.",
}

SITE_SETTING_KEYS = (
    "logo",
    "about_text",
    "privacy_text",
    "policies_text",
    "social_instagram",
    "social_facebook",
    "social_linkedin",
)


def _rnd_pw(length: int = 6) -> str:
    alphabet = "abcdefghijklmnopqrstuvwxyz0123456789"
    return "".join(secrets.choice(alphabet) for _ in range(length))


def get_super_admin_state() -> Dict[str, Any]:
    """Return full Super Admin dataset directly from shared Turso/SQLite for SOC Admin Panel."""
    res = execute_pipeline([
        {"type": "execute", "stmt": {"sql": "SELECT id, name, loc, det, email, logo FROM institutes;"}},
        {"type": "execute", "stmt": {"sql": "SELECT id, pw, role, name, inst, email FROM users WHERE role = 'institute';"}},
        {"type": "execute", "stmt": {"sql": "SELECT key, value FROM system_config WHERE key IN ('logo', 'about_text', 'privacy_text', 'policies_text', 'social_instagram', 'social_facebook', 'social_linkedin');"}},
        {"type": "close"},
    ])
    results = res.get("results", [])
    inst_rows = _safe_extract(results, 0)
    user_rows = _safe_extract(results, 1)
    cfg_rows = _safe_extract(results, 2)

    pw_map = {}
    email_map = {}
    for u in user_rows:
        uid_low = str(u.get("id") or "").strip().lower()
        inst_low = str(u.get("inst") or "").strip().lower()
        for k in (uid_low, inst_low):
            if k:
                pw_map[k] = str(u.get("pw") or "-")
                if u.get("email"):
                    email_map[k] = str(u.get("email") or "")

    institutes = []
    for ins in inst_rows:
        iid = str(ins.get("id") or "")
        k = iid.strip().lower()
        institutes.append({
            "id": iid,
            "name": str(ins.get("name") or iid),
            "loc": str(ins.get("loc") or ""),
            "det": str(ins.get("det") or ""),
            "email": str(ins.get("email") or email_map.get(k, "")),
            "pw": pw_map.get(k, "-"),
            "has_logo": bool(ins.get("logo")),
        })

    cfg = {str(r.get("key") or ""): str(r.get("value") or "") for r in cfg_rows}
    site_settings = {
        "about_text": cfg.get("about_text") or DEFAULT_SITE_TEXTS["about_text"],
        "privacy_text": cfg.get("privacy_text") or DEFAULT_SITE_TEXTS["privacy_text"],
        "policies_text": cfg.get("policies_text") or DEFAULT_SITE_TEXTS["policies_text"],
        "social_instagram": cfg.get("social_instagram") or "",
        "social_facebook": cfg.get("social_facebook") or "",
        "social_linkedin": cfg.get("social_linkedin") or "",
    }
    return {
        "institutes": institutes,
        "logo": cfg.get("logo") or "",
        "site_settings": site_settings,
    }


def admin_create_institute(name: str, email: str = "", loc: str = "", det: str = "", actor_ip: str = "") -> Dict[str, Any]:
    clean_name = (name or "").strip()
    if not clean_name:
        raise ValueError("Institute name is required.")
    inst_id = re.sub(r"[^a-z0-9_-]", "", clean_name.lower().replace(" ", "")) or clean_name
    existing_u = query("SELECT id FROM users WHERE LOWER(id) = LOWER(?);", [inst_id])
    existing_i = query("SELECT id FROM institutes WHERE LOWER(id) = LOWER(?);", [inst_id])
    if existing_u or existing_i:
        raise ValueError(f'An institute with ID "{inst_id}" already exists. Choose a different name.')

    pw = _rnd_pw(6)
    clean_email = (email or "").strip()
    clean_loc = (loc or "").strip()
    clean_det = (det or "").strip()
    execute_pipeline([
        {
            "type": "execute",
            "stmt": {
                "sql": "INSERT INTO institutes (id, name, loc, det, email) VALUES (?, ?, ?, ?, ?);",
                "args": [_format_arg(x) for x in (inst_id, clean_name, clean_loc, clean_det, clean_email)],
            },
        },
        {
            "type": "execute",
            "stmt": {
                "sql": "INSERT INTO users (id, pw, role, name, inst, email) VALUES (?, ?, 'institute', ?, ?, ?);",
                "args": [_format_arg(x) for x in (inst_id, pw, clean_name, inst_id, clean_email)],
            },
        },
        {"type": "close"},
    ])
    log_event("ADMIN_INSTITUTE_CREATED", "INFO", actor_ip, "igyr", f"Created institute {clean_name} ({inst_id})")
    return {"id": inst_id, "name": clean_name, "email": clean_email, "loc": clean_loc, "det": clean_det, "pw": pw}


def admin_reset_institute_password(inst_id: str, new_pw: str = "", actor_ip: str = "") -> Dict[str, Any]:
    clean_id = (inst_id or "").strip()
    if not clean_id:
        raise ValueError("Institute ID is required.")
    final_pw = (new_pw or "").strip() or _rnd_pw(6)
    inst_rows = query("SELECT id, name, email FROM institutes WHERE id = ? OR LOWER(id) = LOWER(?);", [clean_id, clean_id])
    inst_name = inst_rows[0]["name"] if inst_rows else clean_id
    inst_email = (inst_rows[0].get("email") or "") if inst_rows else ""

    existing_u = query("SELECT id FROM users WHERE LOWER(id) = LOWER(?) OR (role = 'institute' AND LOWER(inst) = LOWER(?));", [clean_id, clean_id])
    if existing_u:
        execute(
            "UPDATE users SET pw = ? WHERE LOWER(id) = LOWER(?) OR (role = 'institute' AND LOWER(inst) = LOWER(?));",
            [final_pw, clean_id, clean_id],
        )
    else:
        execute(
            "INSERT INTO users (id, pw, role, name, inst, email) VALUES (?, ?, 'institute', ?, ?, ?);",
            [clean_id, final_pw, inst_name, clean_id, inst_email],
        )
    log_event("ADMIN_INSTITUTE_PW_RESET", "INFO", actor_ip, clean_id, f"Super Admin reset password for {inst_name}")
    return {"id": clean_id, "name": inst_name, "pw": final_pw}


def admin_delete_institute(inst_id: str, actor_ip: str = "") -> None:
    clean_id = (inst_id or "").strip()
    if not clean_id:
        raise ValueError("Institute ID is required.")
    clean_lower = clean_id.lower()
    stmts = [
        ("DELETE FROM institutes WHERE id = ? OR LOWER(id) = ?;", [clean_id, clean_lower]),
        ("DELETE FROM users WHERE inst = ? OR LOWER(inst) = ? OR id = ? OR LOWER(id) = ?;", [clean_id, clean_lower, clean_id, clean_lower]),
        ("DELETE FROM students WHERE inst = ? OR LOWER(inst) = ?;", [clean_id, clean_lower]),
        ("DELETE FROM classes WHERE inst = ? OR LOWER(inst) = ?;", [clean_id, clean_lower]),
        ("DELETE FROM subjects WHERE inst = ? OR LOWER(inst) = ?;", [clean_id, clean_lower]),
        ("DELETE FROM attendance WHERE inst = ? OR LOWER(inst) = ?;", [clean_id, clean_lower]),
        ("DELETE FROM payments WHERE inst = ? OR LOWER(inst) = ?;", [clean_id, clean_lower]),
        ("DELETE FROM timetables WHERE inst = ? OR LOWER(inst) = ?;", [clean_id, clean_lower]),
        ("DELETE FROM materials WHERE inst = ? OR LOWER(inst) = ?;", [clean_id, clean_lower]),
        ("DELETE FROM announcements WHERE inst = ? OR LOWER(inst) = ?;", [clean_id, clean_lower]),
        ("DELETE FROM exams WHERE inst = ? OR LOWER(inst) = ?;", [clean_id, clean_lower]),
        ("DELETE FROM results WHERE inst = ? OR LOWER(inst) = ?;", [clean_id, clean_lower]),
        ("DELETE FROM fee_bills WHERE inst = ? OR LOWER(inst) = ?;", [clean_id, clean_lower]),
        ("DELETE FROM teacher_attendance WHERE inst = ? OR LOWER(inst) = ?;", [clean_id, clean_lower]),
    ]
    reqs = [{"type": "execute", "stmt": {"sql": sql, "args": [_format_arg(a) for a in args]}} for sql, args in stmts] + [{"type": "close"}]
    execute_pipeline(reqs)
    log_event("ADMIN_INSTITUTE_DELETED", "HIGH", actor_ip, clean_id, f"Super Admin permanently wiped institute {clean_id}")


def admin_save_site_settings(settings: Dict[str, Any], actor_ip: str = "") -> Dict[str, str]:
    stmts = []
    saved: Dict[str, str] = {}
    for key in SITE_SETTING_KEYS:
        if key in settings:
            val = str(settings.get(key) or "").strip()
            stmts.append((
                "INSERT INTO system_config (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value;",
                [key, val],
            ))
            saved[key] = val
    if stmts:
        reqs = [{"type": "execute", "stmt": {"sql": sql, "args": [_format_arg(a) for a in args]}} for sql, args in stmts] + [{"type": "close"}]
        execute_pipeline(reqs)
        ev = "ADMIN_LOGO_UPDATED" if list(saved.keys()) == ["logo"] else "ADMIN_SETTINGS_UPDATED"
        log_event(ev, "INFO", actor_ip, "igyr", f"Updated keys: {', '.join(saved.keys())}")
    return saved
