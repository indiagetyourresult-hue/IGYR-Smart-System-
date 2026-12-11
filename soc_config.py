import os
import secrets
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
PARENT_DIR = BASE_DIR.parent

# Load SOC/.env first, then optionally fall back to parent ../.env for shared DB credentials (excluding PORT/HOST)
for env_candidate in (BASE_DIR / ".env", PARENT_DIR / ".env"):
    if env_candidate.exists():
        is_parent = env_candidate == (PARENT_DIR / ".env")
        try:
            with open(env_candidate, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith("#") and "=" in line:
                        k, v = line.split("=", 1)
                        key = k.strip()
                        if is_parent and key in ("PORT", "HOST"):
                            continue
                        os.environ.setdefault(key, v.strip())
        except Exception:
            pass

PORT = int(os.environ.get("SOC_PORT") or os.environ.get("PORT", "5700"))
HOST = os.environ.get("HOST", "0.0.0.0")

TURSO_DATABASE_URL = os.environ.get(
    "TURSO_DATABASE_URL",
    "libsql://igyr-samrt-paltform-igyr.aws-ap-south-1.turso.io"
)
TURSO_HTTP_URL = TURSO_DATABASE_URL.replace("libsql://", "https://")
TURSO_AUTH_TOKEN = os.environ.get("TURSO_AUTH_TOKEN", "")

# Detect Render deployment automatically if MAIN_SERVER_URL is not explicitly set
_IS_RENDER = bool(os.environ.get("RENDER") or os.environ.get("RENDER_SERVICE_ID"))
DEFAULT_MAIN_URL = (
    "https://igyrmannagementplatform.vercel.app"
    if _IS_RENDER
    else "http://localhost:5500"
)
MAIN_SERVER_URL = os.environ.get("MAIN_SERVER_URL", DEFAULT_MAIN_URL).rstrip("/")
SOC_PUBLIC_URL = os.environ.get("SOC_PUBLIC_URL", "https://igyr-smart-system.onrender.com").rstrip("/")

# SOC Operator User ID defaults to 'igyr'; password MUST be supplied via SOC_ADMIN_PASS env var (never stored in code)
SOC_ADMIN_USER = os.environ.get("SOC_ADMIN_USER", "igyr")
SOC_ADMIN_PASS = os.environ.get("SOC_ADMIN_PASS", "")
SOC_SESSION_SECRET = os.environ.get("SOC_SESSION_SECRET", "") or secrets.token_hex(32)

# Super Admin Portal credentials (saved in Render Environment Variables; never stored in code)
SUPER_ADMIN_USER = os.environ.get("SUPER_ADMIN_USER", SOC_ADMIN_USER or "igyr")
SUPER_ADMIN_PASS = os.environ.get("SUPER_ADMIN_PASS", "")

# Turso database storage quota set to 5 GB (5120 MB)
DB_QUOTA_MB = float(os.environ.get("DB_QUOTA_MB", "5120"))
LOCAL_SQLITE_PATH = PARENT_DIR / "local_db.sqlite"
