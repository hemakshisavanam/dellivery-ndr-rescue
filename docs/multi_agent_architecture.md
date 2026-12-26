# Multi-Agent Architecture (17 Specialized Agents)

## Design Principles
- **Honest Engine Classification:** Only `intent_detection` uses a hybrid LLM fallback (`hybrid_llm`, Gemini with PII-masked input when configured). Every other agent is honestly labeled `rule_based` or `deterministic_service`.
- **No Duplicate Execution:** Central `MultiAgentOrchestrator` selects agents conditionally based on intent, pending confirmation, and shipment state.
- **Safety Veto:** `safety_policy` runs before any state mutation and blocks `STOP` opt-outs, card/OTP leaks, discount/refund promises, and abusive chats.
- **Persistent Auditability:** Every execution writes a PII-masked `AgentExecution` row linked to `AgentRegistry` (`agent_id`) and automatically creates `Escalation` rows when escalating.

## Execution Lifecycle States
`completed` · `running` · `waiting` · `blocked` · `failed` · `escalated`

## Complete Agent Catalog
| # | Key | Category | Engine Type | Role |
|---|---|---|---|---|
| 1 | `ndr_detection` | Ingestion | `rule_based` | NDR reason classification & initial priority |
| 2 | `language_intelligence` | NLP | `rule_based` | EN / HI / Hinglish / TA detection |
| 3 | `intent_detection` | NLP | `hybrid_llm` | Intent + confidence (rules + Gemini fallback) |
| 4 | `customer_conversation` | Communication | `rule_based` | Localized templates & confirmation prompts |
| 5 | `resolution_strategy` | Decision | `rule_based` | Conditional workflow routing |
| 6 | `address_validation` | Validation | `deterministic_service` | Address extraction + TMS pincode check |
| 7 | `delivery_scheduling` | Validation | `deterministic_service` | IST today..+3d (no Sundays) & slot validation |
| 8 | `payment_prepaid` | Payments | `rule_based` | Safe COD-to-prepaid link flow |
| 9 | `safety_policy` | Governance | `rule_based` | STOP, PII masking, no-promise veto |
| 10 | `tms_integration` | Integration | `deterministic_service` | 30 RPM, idempotent writes, retries, verify |
| 11 | `reminder` | Automation | `rule_based` | Max 1 reminder, then escalate |
| 12 | `human_escalation` | Operations | `rule_based` | Routes disputes/abuse/failures to ops |
| 13 | `shipment_assignment` | Dispatch | `deterministic_service` | Least-loaded active agent assignment |
| 14 | `route_optimization` | Dispatch | `deterministic_service` | City/pincode zone stop ordering (no fake GPS) |
| 15 | `sla_priority` | Governance | `rule_based` | Attempt/COD/reason urgency scoring |
| 16 | `quality_assurance` | Governance | `rule_based` | Post-TMS confirmation & sync gate |
| 17 | `notification` | Operations | `deterministic_service` | Dispatches structured operational alerts |

## Conditional Routing Flow
```text
NDR Event -> ndr_detection -> language_intelligence -> customer_conversation (opening)
Customer Turn -> language_intelligence -> intent_detection -> safety_policy (veto gate)
  |-- opt_out ----------> tms_integration (opt-out) -> notification -> customer_conversation
  |-- abusive_close ----> Escalation + human_escalation -> customer_conversation (no write-back)
  |-- no_promise -------> customer_conversation (policy refusal)
  |-- address_update ---> resolution_strategy -> address_validation (TMS pincode) -> customer_conversation
  |-- reattempt --------> resolution_strategy -> delivery_scheduling -> customer_conversation
  |-- prepaid ----------> resolution_strategy -> payment_prepaid -> customer_conversation
  |-- confirm ----------> tms_integration -> quality_assurance -> notification -> customer_conversation
```
