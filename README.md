# IGYR SOC (Cyber Operating Centre)

Standalone security operations, database monitoring, and live portal control center for the **IGYR Smart Platform**, ready for **Render.com** deployment.

## Capabilities
- **Dual Theme Support:** Switch seamlessly between **Dark Mode** and **White (Light) Mode** (`igyr_soc_theme`).
- **Environment-Based SOC Authentication:** Operator ID (`igyr`) with password set exclusively via `SOC_ADMIN_PASS` in Render Environment Variables (not hardcoded in source files).
- **Main Server Health & Security Monitor:** Live latency ping, HTTP response verification, SSL/TLS & security headers audit, rate-limit status, active OTP sessions, and PBKDF2 encryption coverage.
- **Total & Used Database Telemetry (5 GB Quota):** Real-time Turso page allocation (`PRAGMA page_count * page_size`), row payload storage size, `5 GB` (`5120 MB`) quota percentage gauge, and table-by-table storage breakdown.
- **Institute-Wise Database Usage:** Per-institute record counts (`students`, `teachers`, `classes`, `subjects`, `attendance`, `payments`, `fee_bills`, `materials`, `exams`, `results`) and exact KB/MB storage share.
- **Main Public Page Maintenance Switch (`ON / OFF`):** Instantly places the main portal public login page into Maintenance Mode with a custom message.
- **Forgot Password OTP Switch (`ON / OFF`):** Instantly enables or disables Forgot Password / OTP recovery on both the main frontend and backend endpoints.
- **IP Rate-Limit & Threat Mitigation:** Live security event feed (`security_logs`), active rate-limit lockouts, IP blocklist management, and remote rate-limit unlock.

## Run Locally
```bash
cd SOC
python3 app.py
```
Open: `http://localhost:5700`

## Deploy `SOC` on Render.com
1. Create a **New Web Service** on [Render](https://render.com) connected to your repository.
2. Set **Root Directory** to `SOC`.
3. Set **Runtime** to `Python 3`.
4. Set **Build Command**: `pip install -r requirements.txt`
5. Set **Start Command**: `python app.py`
6. Set **Health Check Path**: `/health`
   - Monitoring / Uptime Endpoints (`GET` and `HEAD`):
     - `https://igyr-smart-system.onrender.com/health`
     - `https://igyr-smart-system.onrender.com/api/health`
     - `https://igyr-smart-system.onrender.com/healthz`
     - `https://igyr-smart-system.onrender.com/ping`
7. Add Environment Variables in Render Dashboard:
   - `TURSO_DATABASE_URL` — Your Turso database URL
   - `TURSO_AUTH_TOKEN` — Your Turso auth token
   - `MAIN_SERVER_URL` — `https://igyrmannagementplatform.vercel.app`
   - `SOC_ADMIN_USER` — `igyr`
   - `SOC_ADMIN_PASS` — Your SOC operator password (entered privately in Render only)
   - `SUPER_ADMIN_USER` — `igyr`
   - `SUPER_ADMIN_PASS` — Super Admin portal password for **SOC → Admin Login** (entered privately in Render only; public portal blocks Super Admin logins)
   - `DB_QUOTA_MB` — `5120` (5 GB)
