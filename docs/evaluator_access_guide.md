# Evaluator & Faculty Demo Access Guide — Dellivery NDR Rescue

## 1. Live Application URL
`https://<your-render-service>.onrender.com` *(replace with your live Render URL)*

## 2. How Evaluators Sign In
1. Open `/login` on the live application.
2. Click **`Evaluator Demo Login`** (visible when `DEMO_EVALUATOR_EMAIL` and `DEMO_EVALUATOR_PASSWORD` are configured in Render).
3. You are automatically placed into **Read-Only Evaluator Mode** and redirected to `/dashboard`.
   - You can also sign in with the evaluator email/password shared privately by the project owner.

## 3. What Evaluators Can Explore (Read-Only Safe Mode)
- **Dashboard (`/dashboard`):** Live database KPIs, NDR reason & language charts, estimated unit economics.
- **Multi-Agent Control Center (`/agents` & `/agents/<name>`):** All 17 specialized agents, honest `engine_type` labels (`hybrid_llm`, `rule_based`, `deterministic_service`), metrics, and execution history.
- **Agent Workflow (`/workflow`):** Interactive step-by-step execution graph for real shipments.
- **Shipments & Timeline (`/shipments`, `/shipments/<awb>`):** Search, filter, paginate, view PII-masked customer details and vertical lifecycle timeline.
- **Interactive Map (`/map`):** Leaflet + OpenStreetMap view with city-level reference labels (`City-level reference (not live GPS)`) and city-wise analytics.
- **Analytics (`/analytics`):** Live Chart.js visualizations including 17-agent activity.
- **Conversations & Escalations (`/conversations`, `/operations`):** Inspect multilingual threads and agent traces (read-only).

## 4. Security Boundaries (Enforced on Backend)
Evaluator accounts receive **`403 Forbidden`** on all destructive, privileged, or external TMS actions:
- `/admin`, `/assignments`, `/workforce`, `/jobs`, `/logs`, `/settings`
- `POST /api/admin/*`, `POST /api/shipments/*/assign`, `POST /api/shipments/*/transition`, `POST /api/shipments/*/delivery-attempt`
- `POST /api/shipments/*/start-chat`, `POST /api/conversations/*/customer-reply`, `takeover`, `resume-ai`, `human-message`, `remind`
- `POST /api/resolutions/*/retry`, `POST /api/tms/poll`, `POST /api/jobs/run`, `GET /api/exports/*`

## 5. Render Environment Variables (Owner Setup)
In **Render Dashboard → Web Service → Environment**, add:
- `DEMO_EVALUATOR_EMAIL` = `evaluator@dellivery.local` *(or any dedicated email)*
- `DEMO_EVALUATOR_PASSWORD` = `<choose a strong unique password — never commit to Git>`

Save changes. On restart, `app.py` idempotently creates the `evaluator` account with a Werkzeug password hash if it does not already exist (it **never** overwrites existing passwords or modifies Admin/Agent accounts).

## 6. Resetting or Disabling Evaluator Access
- **Disable demo button immediately:** Clear `DEMO_EVALUATOR_PASSWORD` in Render Environment and redeploy, or deactivate the evaluator user in **`/admin`**.
- **Rotate password:** Deactivate/update the user from `/admin` or via a secure admin password reset.
