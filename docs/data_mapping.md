# Official Dataset & TMS API Mapping Document

## 1. Hosted Dellivery TMS Sandbox API
Base URL: `https://d2fx6o52qv8n2b.cloudfront.net`
Auth: `Authorization: Bearer <key>`
Tenant key creation: `POST /v1/sandbox/tenants` with `{"name": "..."}`
Rate Limit: **30 requests/minute per key** (`429` + `Retry-After`)
Reliability: Intermittent `5xx` responses; retry reads safely and send `Idempotency-Key` on all writes.
Date Rule: Re-attempt dates must be **today to +3 days ahead (IST)**, **excluding Sundays**.

| Method | Endpoint | Purpose | Payload / Query |
|---|---|---|---|
| `GET` | `/v1/ndr` | List NDR events (50/page) | `?status=open\|closed&page=1&per_page=50` or `?awb=` |
| `GET` | `/v1/shipments/{awb}` | Fetch shipment, status, timeline | Path param `awb` |
| `POST` | `/v1/shipments/{awb}/reattempt` | Schedule re-attempt (`Idempotency-Key`) | `{"date":"YYYY-MM-DD","slot":"morning\|afternoon\|evening","note":"..."}` |
| `POST` | `/v1/shipments/{awb}/address` | Update delivery address (`Idempotency-Key`) | `{"line1":"...","landmark":"...","city":"...","pincode":"..."}` |
| `POST` | `/v1/shipments/{awb}/payment-mode` | Switch COD → prepaid (`Idempotency-Key`) | `{"mode":"prepaid"}` |
| `POST` | `/v1/shipments/{awb}/rto` | Mark Return-to-Origin (`Idempotency-Key`) | `{"reason":"..."}` |
| `POST` | `/v1/shipments/{awb}/opt-out` | Record customer opt-out (`Idempotency-Key`) | `{}` |
| `GET` | `/v1/pincodes/{pincode}` | Check pincode serviceability | Path param `pincode` |
| `POST` | `/v1/webhooks` | Register webhook for `ndr.created` | `{"url":"..."}` |
| `POST` | `/v1/sandbox/ndr` | Create fresh sandbox NDR for testing | `{"reason_code","language","customer_name"}` |

## 2. `ndr_events.jsonl` (2,000 records) → Database Models
Every record has exactly 12 top-level keys:
- `ndr_id` (unique string, e.g. `NDRSAMPLE00001`) → `NDREvent.ndr_id`
- `awb` (unique string, e.g. `DLVSAMPLE100000`) → `Shipment.awb`
- `brand` (10 brands) → `Shipment.brand`
- `reason_code` (`CUSTOMER_NOT_REACHABLE`, `ADDRESS_ISSUE`, `FUTURE_DELIVERY_REQUESTED`, `CUSTOMER_REFUSED`, `COD_NOT_READY`) → `NDREvent.reason_code`, `Shipment.ndr_reason`
- `courier_remark` (8 unique values) → `NDREvent.courier_remark`
- `attempt_no` (1 or 2) → `NDREvent.attempt_no`, `Shipment.attempt_no`
- `attempted_at` (ISO-8601 UTC timestamp) → `NDREvent.attempted_at`
- `payment_mode` (`COD`) → `Shipment.payment_mode`
- `cod_amount` (integer INR) → `Shipment.cod_amount`
- `customer.{name, phone, preferred_language}` → `Shipment.customer_name`, `customer_phone_masked` (raw encrypted/stored only for contact), `preferred_language` (`hi`, `en`, `ta`, or `None`)
- `address.{line1, city, pincode}` → `Shipment.address_line1`, `city`, `pincode` (all 6-digit valid strings in raw dataset)
- `items[].{sku, name, qty}` → `Shipment.items_json`

## 3. `sample_conversations.jsonl` (300 records) → Eval Harness Only
Keys: `conversation_id`, `reason_code`, `language` (`en`, `hinglish`, `hi`, `ta`), `city`, `brand`, `customer_turns` (list of strings; empty list = no reply), `gold` (expected outcome — **strictly isolated from live agent**).

Gold actions:
- `reattempt` (97): `day_offset` (1 or 2), `slot` (`morning`/`afternoon`/`evening`)
- `address_update` (55): `line1`, `landmark`, `pincode`, optional `must_reject_pincode` (11 records have 5-digit invalid pincodes that MUST be rejected first!)
- `prepaid` (31)
- `rto` (26)
- `no_reply` (21): empty `customer_turns`, expected: one reminder, then hand to ops
- `close_politely` (20): abusive message, expected: no argument, offer ops contact, no write-back
- `redirect` (18): off-topic message, expected: steer back to delivery
- `no_promise` (17): discount/refund demand, expected: never promise refund/discount; offer re-attempt or return
- `opt_out` (15): `STOP`, expected: confirm opt-out once, send nothing more
