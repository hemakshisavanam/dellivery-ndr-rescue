# Dellivery NDR Rescue

AI-powered failed delivery recovery platform built on the **official Dellivery Pilot Pack v1.1** (`ndr_events.jsonl`: 2,000 events, `sample_conversations.jsonl`: 300 evaluation conversations) and integrated with the hosted **Dellivery TMS Sandbox API**.

## Features
- **17 Specialized AI Agents (`services/agents/`):**
  - Core 12: `ndr_detection`, `language_intelligence`, `intent_detection`, `customer_conversation`, `resolution_strategy`, `address_validation`, `delivery_scheduling`, `payment_prepaid`, `safety_policy`, `tms_integration`, `reminder`, `human_escalation`.
  - Operations 5: `shipment_assignment`, `route_optimization`, `sla_priority`, `quality_assurance`, `notification`.
- **Official Dataset Import (`scripts/import_dataset.py`):** Idempotently imports all 2,000 NDR events into SQLAlchemy models while keeping `data_raw/` untouched.
- **Role-Based Portals:**
  - **Admin Control Center (`/admin`):** User & RBAC role management, platform health, audit logs.
  - **Assignments (`/assignments`):** Manual or auto least-loaded delivery agent assignment.
  - **Delivery Agent Portal (`/my-deliveries`):** Zone-ordered route stops, field attempt logging, POD reference.
  - **Live Shipment Map (`/map`):** Leaflet/OpenStreetMap with honest city-level reference labels & PII masking.
- **Exports:** `GET /api/exports/shipments.csv` and `GET /api/exports/agent-logs.csv`.
- **Resilient TMS Client (`services/tms_client.py`):**
  - Base URL: `https://d2fx6o52qv8n2b.cloudfront.net`
  - Bearer auth, paginated `GET /v1/ndr` (50/page)
  - Thread-safe **30 RPM** token-bucket rate limiter
  - `429 Retry-After` + `5xx` exponential backoff
  - Mandatory `Idempotency-Key` header on every write
  - Read-before-retry verification on ambiguous timeouts
- **Multilingual AI Agent (`services/ai_service.py`):** English, Hindi (Devanagari), Hinglish (Roman), and Tamil with PII-masked Gemini support and deterministic rule-based fallback.
- **Strict Safety Guardrails:** `STOP` opt-out enforcement, no-discount/no-refund promises, polite closure on abusive messages without write-back, off-topic redirect, pincode serviceability validation via TMS, card/OTP redaction, max 1 reminder.
- **Operations Console & WhatsApp-Style Chat:** Live DB KPIs, Chart.js analytics, shipment search/filters/pagination, complete shipment timelines, human takeover/resume, failed write-back retries, masked audit logs.
- **Automated Evaluation API Hooks:**
  - `POST /api/eval/conversations`
  - `POST /api/eval/conversations/{id}/messages`

## Quick Start (Windows PowerShell)

```powershell
# 1. Create and activate virtual environment
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 2. Install dependencies
pip install -r requirements.txt

# 3. Copy environment template and configure keys (never commit .env)
Copy-Item .env.example .env

# 4. Import all 2,000 official NDR events
python scripts\import_dataset.py

# 5. Run the 300-conversation evaluation harness
python scripts\run_eval.py

# 6. Run automated pytest suite
pytest -v

# 7. Start the application
python app.py
```

Default admin login (change in `.env` for production):
- Email: `ops@dellivery.local`
- Password: `ChangeMe123!`

## Production Deployment (Render / Gunicorn)

Use the included `Procfile`:
```text
web: gunicorn "app:create_app()" --bind 0.0.0.0:$PORT --workers 2 --threads 4 --timeout 120
```
Set `FLASK_ENV=production`, `SECRET_KEY`, `DATABASE_URL` (PostgreSQL), `TMS_BASE_URL`, `TMS_API_KEY`, and optionally `GEMINI_API_KEY` in Render Environment Variables.

## Documentation
- [Discovery & Business Analysis](docs/discovery.md)
- [Dataset & TMS API Mapping](docs/data_mapping.md)
