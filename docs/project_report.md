# Dellivery NDR Rescue — Final Project Report

## 1. Problem Statement & Motivation
Approximately **18% of Cash-on-Delivery (COD) shipments** fail on the first delivery attempt, generating Non-Delivery Reports (NDRs). Manual calling desks reach only ~35% of customers before couriers mark shipments for Return-to-Origin (RTO), costing brands **INR 150–200** per RTO in two-way freight (pilot baseline RTO rate: **31%**).

**Objective:** Build an AI-powered, multilingual, multi-agent NDR rescue and delivery operations platform using the **official Dellivery Pilot Pack v1.1** (`2,000` NDR events, `300` gold evaluation conversations) and the hosted **Dellivery TMS Sandbox API**.

## 2. System Architecture

```mermaid
flowchart LR
    TMS["Dellivery TMS Sandbox (30 RPM)"] --> Client["TMSClient (Retry + Idempotency-Key)"]
    Client --> NDR["NDR Ingestion (ndr_service.py)"]
    NDR --> DB[("SQLAlchemy DB (19 Tables)")]
    DB --> Orch["MultiAgentOrchestrator (17 Agents)"]
    Orch --> Safety["Safety & Policy Veto (STOP / PII / No-Promise)"]
    Safety --> WB["Idempotent Write-back + QA Gate"]
    WB --> Client
    Orch --> UI["Role-Based Flask Command Center"]
```

## 3. Core Technical Components
- **Backend:** Python 3.11, Flask Blueprints, SQLAlchemy ORM, Flask-Migrate (Alembic), Flask-Login, Flask-WTF (CSRF), Gunicorn (`Procfile`).
- **Database (19 models):** `User`, `Shipment`, `NDREvent`, `Customer`, `Conversation`, `Message`, `Resolution`, `TimelineEvent`, `AuditLog`, `Reminder`, `Notification`, `AgentRegistry`, `AgentExecution`, `ShipmentAssignment`, `DeliveryAttempt`, `Escalation`, `RouteRecord`, `ProofOfDelivery`, `BackgroundJobRun`.
- **17 Specialized Agents (`services/agents/`):**
  - Core 12: `ndr_detection`, `language_intelligence`, `intent_detection` (`hybrid_llm`: rules + optional Gemini), `customer_conversation`, `resolution_strategy`, `address_validation`, `delivery_scheduling`, `payment_prepaid`, `safety_policy`, `tms_integration`, `reminder`, `human_escalation`.
  - Operational 5: `shipment_assignment`, `route_optimization`, `sla_priority`, `quality_assurance`, `notification`.
- **Security & RBAC:** Four roles (`admin`, `ops_lead`, `agent`, `viewer`) enforced on backend routes/APIs. Public registration restricts to `agent`/`viewer`. PII masked in LLM prompts, logs, and map APIs. `STOP` opt-out enforced permanently.
- **Interactive Map (`/map`):** Leaflet + OpenStreetMap across the 10 real pilot cities, honestly labeled `City-level reference (not live GPS)`, with city-wise analytics and agent-filtered route plans.
- **Background Automation & SLA (`/jobs`, `/notifications`):** Real DB-backed SLA monitor (deduplicated alerts), safe idempotent TMS write-back retry runner with max-retry escalation, single-reminder sweep respecting opt-out, and TMS feed polling.

## 4. Verified Results
- **Automated Test Suite (`pytest -v`):** **35 / 35 passed (0 failed, 0 skipped, 0 warnings)**.
- **Official 300-Conversation Eval (`scripts/run_eval.py`):** **300 / 300 (100.0%)** across all 9 actions and all 4 languages (`en` 94/94, `hi` 69/69, `hinglish` 88/88, `ta` 49/49).
- **Eval API Contract:** Exact compatibility preserved for `POST /api/eval/conversations` and `POST /api/eval/conversations/{id}/messages`.
- **Cold App Startup:** `220.8 ms`; `/api/metrics`: `12.7 ms`; `/shipments`: `21.2 ms`; `/dashboard`: `49.0 ms`.

## 5. Honest Limitations & Production Next Steps
- Map coordinates are city-level reference points (no live vehicle GPS or external OSRM routing key configured).
- Production deployment should switch `DATABASE_URL` to PostgreSQL, set `FLASK_ENV=production`, rotate default passwords, and run via Gunicorn behind HTTPS.
