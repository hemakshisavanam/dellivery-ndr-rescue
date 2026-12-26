# Module M1: Discovery & Business Analysis — Dellivery NDR Rescue

## 1. Executive Summary & Target Users
Approximately **18% of COD shipments** fail on the first delivery attempt, generating Non-Delivery Reports (NDRs). Each Return-to-Origin (RTO) costs brands **INR 150–200** in two-way freight, driving brand churn (current pilot-brand RTO rate: **31%**).

**Target Users:**
1. **End Customers (COD buyers)** across India (10 pilot cities; English, Hindi, Hinglish, Tamil).
2. **NDR Desk Agents (40-person Gurugram team, led by Fatima)** who monitor escalations, handle abusive/disputed cases, and take over conversations.
3. **Operations Leadership (Ritu Malhotra, Head of Last-Mile Ops)** tracking rescue rates, RTO reduction, SLA adherence, and cost per rescued shipment (< INR 10 target).
4. **TMS / Engineering Team (Karan)** owning API reliability, idempotency, and pincode serviceability.

## 2. Existing vs. Proposed Workflow

| Dimension | Current Manual Workflow | Proposed Automated Workflow |
|---|---|---|
| Trigger | Spreadsheet export of failed attempts | Paginated TMS poll (50/page, 30 RPM) + webhook |
| Outreach | Manual phone calls by 40 agents | Automated multilingual chat within 30 min |
| Contact Rate | ~35% (often after RTO cutoff) | Automated outreach to 100% of open NDRs |
| Resolution | Manual notes; double-booking risk | Structured intent + customer confirmation + `Idempotency-Key` |
| Safety / Legal | Ad-hoc discounts, verbal promises | Strict opt-out (`STOP`), PII masking, no-promise guardrails |
| Visibility | Spreadsheets | Live Ops Console, Shipment Timeline, Human Takeover |

## 3. Pilot Dataset Grounding (Measured Facts)
- **NDR Feed (`ndr_events.jsonl`):** 2,000 unique COD events, 2,000 unique AWBs, 10 brands, 10 cities.
  - `CUSTOMER_NOT_REACHABLE`: 757 (37.85%)
  - `ADDRESS_ISSUE`: 462 (23.10%) — Pincode mismatch (176), House no. missing (151), Landmark needed (135)
  - `FUTURE_DELIVERY_REQUESTED`: 270 (13.50%)
  - `CUSTOMER_REFUSED`: 266 (13.30%) — Refused at door (136), Customer says not ordered (130)
  - `COD_NOT_READY`: 245 (12.25%)
  - Customer `preferred_language`: `hi` (675), `None` (613), `en` (452), `ta` (260).
- **Evaluation Set (`sample_conversations.jsonl`):** 300 labeled conversations (`en`: 94, `hinglish`: 88, `hi`: 69, `ta`: 49) spanning 9 gold actions (`reattempt`, `address_update`, `prepaid`, `rto`, `no_reply`, `close_politely`, `redirect`, `no_promise`, `opt_out`). Gold outcomes are **never** exposed to the live agent.

## 4. Measurable KPIs (Target vs. Measured)
- **NDR Contact Rate:** % of imported open NDRs with initial outreach sent (target: ≥95% within 30 min).
- **Customer Response Rate:** % of contacted conversations with ≥1 customer reply.
- **Successful Reattempt Rate:** Confirmed re-attempts written to TMS (4-week goal: >70% delivery success).
- **Address Correction Rate:** % of `ADDRESS_ISSUE` cases with validated pincode + house/landmark confirmed & synced.
- **Delivery Rescue % & RTO Reduction:** Rescued (`reattempt` + `address_update` + `prepaid`) vs. RTO (4-week goal: RTO down from **31% to <24%**).
- **Median Resolution Time:** First outreach to confirmed TMS write-back (4-week goal: **<2 hours**).
- **Cost per Rescued Shipment:** Estimated AI + messaging cost / rescued shipments (target: **≤ INR 10**).
- **AI Conversation Success Rate:** Eval harness exact-action match across the 300 gold conversations.

*(Dashboard clearly separates **measured** pilot/DB counts from **estimated** freight-savings and messaging-cost projections.)*

## 5. Scope, Non-Scope & Constraints
**In Scope:** TMS polling & write-back, multilingual EN/HI/Hinglish/TA agent, reschedule/address/prepaid/refusal/opt-out workflows, human takeover, PII masking, audit logs, ops console, evaluation API hooks, 300-conversation eval harness.

**Out of Scope (v1):** Real WhatsApp Business API provisioning, real payment gateway/OTP collection, real courier app push notifications, automated refund/discount issuance, outbound telephony.

**Hard Operational Constraints:**
- TMS rate limit: **30 requests/minute/key** (`429` + `Retry-After`) and intermittent `5xx` errors.
- Every write MUST send an `Idempotency-Key` header; verify state before retrying ambiguous timeouts.
- Re-attempt window: **today to +3 days (IST)**, **no Sundays**, slots: `morning`, `afternoon`, `evening`.
- Address updates require `line1` (house no.), `landmark`, and a **serviceable 6-digit pincode** checked via `GET /v1/pincodes/{pincode}`.
- Prepaid: trigger TMS payment-mode endpoint only after confirmation; **never** collect card/OTP/bank credentials.
- Max **1 reminder** for non-responders, then escalate to ops desk.
- `STOP`: immediate `POST /v1/shipments/{awb}/opt-out`, confirm once, never message again.
- Zero customer phone numbers/addresses sent in third-party LLM prompts or logs.
- Zero promises of refunds, discounts, or free delivery.

## 6. Risks, Failure Scenarios & Human Escalation
| Scenario | System Handling | Human Intervention |
|---|---|---|
| TMS `429` / `5xx` / timeout | Token-bucket limiter + exponential backoff + state check before write retry | Alert ops queue after max retries |
| Unserviceable pincode | Reject via TMS pincode API, ask customer for valid 6-digit pincode | Escalate if repeatedly invalid |
| Abusive customer | Polite de-escalation, no argument, **no write-back** | Route to ops desk |
| "I never ordered this" | No pressure/argument; confirm RTO if insisted | Ops dispute visibility |
| No reply after 1 reminder | Lock further automation | Hand off to Gurugram desk |
| AI provider outage | Seamless deterministic multilingual rule-based fallback | Logged safely for review |
