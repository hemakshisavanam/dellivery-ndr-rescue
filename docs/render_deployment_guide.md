# Render Deployment Guide — Dellivery NDR Rescue

## Option 1: One-Click Blueprint (`render.yaml`)
1. Push the clean repository to GitHub (Phase C — do **not** include `.env` or `*.db`).
2. In Render Dashboard, click **New → Blueprint** and select your GitHub repository.
3. Render automatically reads [render.yaml](../render.yaml) and provisions:
   - **PostgreSQL database:** `dellivery-ndr-db` (`DATABASE_URL` auto-wired).
   - **Web service:** `dellivery-ndr-rescue` (`PYTHON_VERSION=3.11.10`, health check `/api/health`).
4. Enter the prompted secret values (`sync: false`):
   - `TMS_API_KEY`
   - `GEMINI_API_KEY` (optional)
   - `DEFAULT_ADMIN_PASSWORD` (strong unique password)
   - `DEFAULT_AGENT_PASSWORD` (strong unique password)
5. Deploy. Wait until `/api/health` returns `{"status":"ok","service":"dellivery-ndr-rescue"}`.

## Option 2: Manual Web Service Setup
- **Build Command:** `pip install -r requirements.txt`
- **Start Command:** `gunicorn "app:create_app()" --bind 0.0.0.0:$PORT --workers 2 --threads 4 --timeout 120`
- **Health Check Path:** `/api/health`
- Add all environment variables listed in [docs/environment_variables.md](environment_variables.md).

## First-Time Dataset Import (Post-Deploy)
Open **Render Dashboard → Web Service → Shell** and run once (idempotent — safe to re-run):
```bash
python scripts/import_dataset.py
```
This imports all **2,000** official NDR events from `data_raw/ndr_events.jsonl` and seeds 10 pilot conversations into PostgreSQL.

## Post-Deploy Verification Checklist
1. `GET /api/health` → `200 OK`
2. Open `/login` — verify demo passwords are **not** shown (`FLASK_ENV=production`).
3. Sign in as Admin (`DEFAULT_ADMIN_EMAIL` / `DEFAULT_ADMIN_PASSWORD`) → verify `/admin`, `/agents` (17 agents), `/shipments`, `/map`, and `/analytics`.
4. Sign in as Delivery Agent (`DEFAULT_AGENT_EMAIL` / `DEFAULT_AGENT_PASSWORD`) → verify `/my-deliveries` loads and `/admin` returns `403`.
5. Optionally configure a Render Cron Job to call `POST /api/jobs/run` (`sla_monitor`, `retry_writebacks`, `reminder_sweep`).
