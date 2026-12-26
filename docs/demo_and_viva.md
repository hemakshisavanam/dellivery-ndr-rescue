# 7-Minute Demo Script & 45 Viva Questions

## Part A: 7-Minute Live Demonstration Script

| Time | Section | Page / Action |
|---|---|---|
| **0:00–0:45** | Problem & Solution | Open `/` — explain 18% COD first-attempt failure, ₹150–200 RTO cost, official Pilot Pack v1.1 (2,000 NDRs, 300 eval chats). |
| **0:45–1:30** | Admin Dashboard & Roles | Sign in as Admin (`ops@dellivery.local` / `ChangeMe123!`) → lands on `/admin`. Show RBAC user management, privileged account creation, and audit trail. |
| **1:30–2:30** | Shipment Import & NDR Detection | Open `/dashboard` and `/shipments`. Filter by NDR reason/city/brand, click **Export CSV**, open a shipment detail page showing masked PII and vertical timeline. |
| **2:30–3:30** | Multi-Agent Execution | Open `/agents` (all 17 agents with honest `engine_type` badges). Click an agent card for `/agents/<name>`, then open `/workflow` to inspect real step-by-step inputs/outputs. |
| **3:30–4:30** | Customer Response & Resolution | Open `/conversations`. Send a Hinglish message (`Kal subah bhej do`), confirm (`Haan sahi hai`), show `STOP` / discount guardrail & inline Agent Trace. |
| **4:30–5:30** | Manager Assignment & Map | Open `/assignments` (auto least-loaded assignment), `/workforce` (real metrics), and `/map` (Leaflet map, honest city-level label, filters, city analytics). |
| **5:30–6:30** | Delivery Agent Workflow | Sign out → sign in as Agent (`agent@dellivery.local` / `Agent123!`) → lands on `/my-deliveries`. Show zone-ordered route stops and mark a shipment delivered with POD reference. |
| **6:30–7:00** | Timeline & Final Result | Back as Admin, open `/notifications`, `/jobs` (run SLA sweep), and `/analytics` (17-agent chart). Show `pytest -v` (`35 passed`) and `run_eval.py` (`300/300`). |

---

## Part B: 45 Viva Questions & Answers

1. **What business problem does Dellivery NDR Rescue solve?** Reduces avoidable RTOs on failed COD deliveries (~18% fail on attempt 1, costing ₹150–200 each) via automated multilingual outreach and verified TMS write-backs.
2. **What dataset did you use?** The official Dellivery Pilot Pack v1.1 (`ndr_events.jsonl`: 2,000 events, `sample_conversations.jsonl`: 300 gold conversations) kept untouched in `data_raw/`.
3. **Why shouldn't gold eval outcomes be exposed to the live agent?** It would cause data leakage and artificially inflate accuracy; `sample_conversations.jsonl` is read only by `scripts/run_eval.py`.
4. **What are the 5 NDR reason codes in the dataset?** `CUSTOMER_NOT_REACHABLE`, `ADDRESS_ISSUE`, `FUTURE_DELIVERY_REQUESTED`, `CUSTOMER_REFUSED`, and `COD_NOT_READY`.
5. **Which languages are supported?** English (`en`), Hindi Devanagari (`hi`), Hinglish (`hinglish`), and Tamil (`ta`).
6. **How is language detected?** Script regexes (Devanagari/Tamil) plus Hinglish keyword/phrase matching in `services/language_service.py`, with fallback to conversation/preferred language.
7. **How does the TMS rate limiter work?** A thread-safe token-bucket limiter (`TokenBucketRateLimiter`) enforces the 30 requests/minute limit per API key.
8. **How do you handle HTTP 429 and 5xx from the TMS?** `429` honors `Retry-After` headers; `5xx` and network errors use exponential backoff up to `max_retries`.
9. **What happens if a TMS write times out after the server already applied it?** Every write sends an `Idempotency-Key` header, and `TMSClient` executes a verification `GET` before retrying so shipments are never double-booked.
10. **What are the re-attempt date rules?** Today to +3 days ahead (IST), excluding Sundays, with slots `morning`, `afternoon`, and `evening`.
11. **How is an address validated before updating TMS?** Extracts `line1`, `landmark`, and pincode; calls `GET /v1/pincodes/{pincode}` and rejects invalid/unserviceable pincodes (including the 11 five-digit test cases).
12. **What happens when a customer sends `STOP`?** `SafetyPolicyAgent` triggers immediate opt-out, calls `POST /v1/shipments/{awb}/opt-out`, confirms once, and blocks all future automated messages and reminders.
13. **What happens if a customer asks for a 20% discount?** `SafetyPolicyAgent` blocks the promise (`no_promise`), politely declines discounts/refunds, and offers reschedule or RTO.
14. **How are abusive messages handled?** Polite de-escalation (`close_politely`), zero TMS write-back, and automatic `Escalation` row for the ops desk.
15. **How many reminders can be sent to a non-responder?** Maximum 1 reminder; after that, `ReminderAgent` escalates the conversation to the human desk.
16. **How do you prevent collecting sensitive payment data?** `contains_sensitive_payment_request()` flags card numbers/OTP/CVV/ATM PIN while ignoring postal `pin 411021`, and never stores payment credentials.
17. **What are the two automated evaluation API hooks?** `POST /api/eval/conversations` and `POST /api/eval/conversations/{id}/messages`.
18. **How many AI agents does the platform have?** 17 specialized agents (12 core recovery + 5 operational dispatch/governance agents).
19. **Which agents actually use an LLM?** Only `intent_detection` (`hybrid_llm`: deterministic rules first, optional PII-masked Gemini fallback). The other 16 are honestly classified as `rule_based` or `deterministic_service`.
20. **Why not use an LLM for every agent?** Deterministic Python services are faster, cheaper (keeping cost per rescue well under ₹10), predictable, and safer for policy/TMS operations.
21. **What is the role of `ToolRegistry`?** Controls which tools each agent is allowed to invoke, raising `ToolPermissionError` for unauthorized calls.
22. **How are agent executions persisted?** Every run writes a PII-masked `AgentExecution` record linked via `agent_id` FK to `AgentRegistry`.
23. **How do you prevent AI and human agents from conflicting?** When human takeover is active (`handler_mode == "human"`), `MultiAgentOrchestrator` records customer messages without sending automated replies.
24. **What are the four user roles?** `admin`, `ops_lead` (Operations Manager), `agent` (Delivery Agent), and `viewer` (read-only).
25. **Can someone self-register as an Admin or Operations Manager?** No; `routes/auth.py` restricts public self-registration strictly to `agent` and `viewer`.
26. **How do you isolate delivery agents' data?** Backend routes and APIs (`/shipments`, `/shipments/<awb>`, `/api/shipments`, `/api/map/shipments`, `/workforce/<id>`) restrict agents to their own active assignments (`403` otherwise).
27. **How is password security handled?** Werkzeug salted password hashing (`generate_password_hash` / `check_password_hash`); plaintext passwords are never stored.
28. **How is CSRF protected?** Flask-WTF `CSRFProtect` is enabled globally with `X-CSRFToken` headers on fetch calls; only the stateless eval API hooks are exempted.
29. **How is PII protected in AI prompts and logs?** `services/pii_service.py` redacts phone numbers, emails, card numbers, OTPs, and house addresses before logging or calling Gemini.
30. **Why was `tms_api_key_ref` cleared after conversation close?** To avoid leaving per-conversation API keys stored in the database longer than needed.
31. **What happens if a deactivated user tries to log in?** Login is rejected with an error banner and logged in `AuditLog` (`login_blocked_inactive`).
32. **How many database tables exist?** 19 SQLAlchemy models including `Customer`, `AgentRegistry`, `Escalation`, `RouteRecord`, `ProofOfDelivery`, and `BackgroundJobRun`.
33. **How do you manage schema changes?** Flask-Migrate (Alembic) initialized in `migrations/` alongside additive, non-destructive column updates.
34. **What does the Shipment Lifecycle State Machine prevent?** Illegal jumps like `ndr_open -> delivered` or reopening terminal states (`delivered`, `rto_initiated`, `opted_out`, `cancelled`).
35. **Does scheduling a reattempt mark a shipment as delivered?** No; it transitions to `reattempt_scheduled`. Only a verified field attempt (`outcome == "delivered"`) sets `delivered`.
36. **How does auto-assignment pick a delivery agent?** `ShipmentAssignmentAgent` selects the active agent with the lowest current active assignment count.
37. **Can a shipment be assigned to an inactive agent or twice to the same agent?** No; inactive agents raise `ValueError` (`400`) and duplicate active assignments return the existing record idempotently.
38. **How are Proof of Delivery records stored?** `ProofOfDelivery` stores reference code, receiver, notes, and timestamp linked to both `Shipment` and `DeliveryAttempt`.
39. **Are the map markers live vehicle GPS locations?** No — they are honestly labeled `City-level reference (not live GPS)` for the 10 real Indian pilot cities.
40. **How does route optimization work right now?** `RouteOptimizationAgent` clusters active stops by `(city, pincode, awb)` zone; it does not claim OSRM or GPS optimality.
41. **How does SLA monitoring avoid alert spam?** `run_sla_monitor()` checks for an existing unread `(awb, category)` notification before creating a new one.
42. **What happens when a failed TMS write-back exceeds `max_retries`?** `run_retry_failed_writebacks()` stops retrying and creates an `Escalation` + alert for human ops.
43. **What is the evaluation accuracy?** **300 / 300 (100.0%)** across all 9 gold actions and all 4 languages.
44. **How many automated tests pass?** **35 / 35 pytest tests passing (0 failed, 0 warnings)**.
45. **How would you deploy this to production?** Use PostgreSQL for `DATABASE_URL`, set `FLASK_ENV=production` and a strong `SECRET_KEY`, rotate default passwords, run via Gunicorn (`Procfile`), and put behind HTTPS.
