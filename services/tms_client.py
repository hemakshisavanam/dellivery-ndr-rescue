import logging
import re
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import requests
from flask import current_app

logger = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))


class TMSError(Exception):
    """Base error for TMS API operations."""


class TMSRateLimitError(TMSError):
    """Raised when TMS keeps returning HTTP 429 after retries."""


class TMSAuthError(TMSError):
    """Raised on 401/403 authentication errors."""


class TMSServiceabilityError(TMSError):
    """Raised when pincode is invalid or unserviceable."""


class TokenBucketRateLimiter:
    """Thread-safe rate limiter enforcing max requests per minute (default 30 RPM)."""

    def __init__(self, rpm: int = 30):
        self.rpm = max(1, int(rpm))
        self.min_interval = 60.0 / float(self.rpm)
        self._lock = threading.Lock()
        self._next_allowed = 0.0

    def acquire(self) -> None:
        with self._lock:
            now = time.monotonic()
            if now < self._next_allowed:
                wait = self._next_allowed - now
                self._next_allowed += self.min_interval
            else:
                wait = 0.0
                self._next_allowed = now + self.min_interval
        if wait > 0:
            time.sleep(wait)


_GLOBAL_LIMITERS: dict[str, TokenBucketRateLimiter] = {}
_LIMITER_LOCK = threading.Lock()


def _get_limiter(key: str, rpm: int) -> TokenBucketRateLimiter:
    with _LIMITER_LOCK:
        if key not in _GLOBAL_LIMITERS or _GLOBAL_LIMITERS[key].rpm != rpm:
            _GLOBAL_LIMITERS[key] = TokenBucketRateLimiter(rpm=rpm)
        return _GLOBAL_LIMITERS[key]


def valid_reattempt_dates(today_ist: datetime | None = None, max_days: int = 3) -> list[str]:
    """Return allowed YYYY-MM-DD dates from today to +max_days (IST), excluding Sundays."""
    now = today_ist or datetime.now(IST)
    dates = []
    for offset in range(0, max_days + 1):
        d = now + timedelta(days=offset)
        if d.weekday() == 6:  # Sunday
            continue
        dates.append(d.strftime("%Y-%m-%d"))
    return dates


def resolve_day_offset_date(day_offset: int, today_ist: datetime | None = None) -> str:
    """Convert day_offset (0..3) into a non-Sunday YYYY-MM-DD date within the IST window."""
    now = today_ist or datetime.now(IST)
    target = now + timedelta(days=max(0, min(3, day_offset)))
    if target.weekday() == 6:
        # Advance to Monday if within window, else pull back to Saturday
        if day_offset < 3:
            target += timedelta(days=1)
        else:
            target -= timedelta(days=1)
    return target.strftime("%Y-%m-%d")


class MockTMSBackend:
    """Deterministic in-memory mock TMS backend for tests and local offline demos only."""

    def __init__(self):
        self.shipments: dict[str, dict[str, Any]] = {}
        self.idempotency_store: dict[str, dict[str, Any]] = {}
        self.applied_writes: list[dict[str, Any]] = []
        self.fault_plan: list[int | str] = []  # e.g., [429, 500, "timeout_after_write"]

    def _maybe_inject_fault(self, apply_fn=None):
        if self.fault_plan:
            fault = self.fault_plan.pop(0)
            if fault == "timeout_after_write" and apply_fn is not None:
                apply_fn()
                raise requests.Timeout("Simulated timeout after server applied write")
            if fault == "timeout":
                raise requests.Timeout("Simulated connection timeout")
            if isinstance(fault, int):
                return fault
        return None

    def reset(self):
        self.shipments.clear()
        self.idempotency_store.clear()
        self.applied_writes.clear()
        self.fault_plan.clear()


_MOCK_BACKEND = MockTMSBackend()


def get_mock_tms_backend() -> MockTMSBackend:
    return _MOCK_BACKEND


class TMSClient:
    """
    Production-grade client for the hosted Dellivery TMS Sandbox API.
    Supports:
    - Bearer token auth
    - 30 RPM rate limiting
    - Paginated GET /v1/ndr
    - 429 Retry-After handling & 5xx exponential backoff
    - Mandatory Idempotency-Key on every write
    - Verification GET before retrying after ambiguous timeouts
    - Explicit mock mode ONLY for automated tests / offline dev
    """

    def __init__(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        rpm: int | None = None,
        timeout: float | None = None,
        max_retries: int | None = None,
        mock_mode: bool | None = None,
        session: requests.Session | None = None,
    ):
        cfg = current_app.config if current_app else {}
        self.base_url = (base_url or cfg.get("TMS_BASE_URL") or "https://d2fx6o52qv8n2b.cloudfront.net").rstrip("/")
        self.api_key = api_key if api_key is not None else cfg.get("TMS_API_KEY", "")
        self.rpm = int(rpm if rpm is not None else cfg.get("TMS_RATE_LIMIT_RPM", 30))
        self.timeout = float(timeout if timeout is not None else cfg.get("TMS_TIMEOUT_SECONDS", 15))
        self.max_retries = int(max_retries if max_retries is not None else cfg.get("TMS_MAX_RETRIES", 3))
        self.mock_mode = bool(mock_mode if mock_mode is not None else cfg.get("TMS_MOCK_MODE", False))
        self.session = session or requests.Session()
        self._limiter = _get_limiter(self.api_key or "default", self.rpm)

    def _headers(self, idempotency_key: str | None = None) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        return headers

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict | None = None,
        json_body: dict | None = None,
        idempotency_key: str | None = None,
        verify_fn=None,
    ) -> dict[str, Any]:
        url = f"{self.base_url}{path}"
        is_write = method.upper() in ("POST", "PUT", "PATCH", "DELETE")
        if is_write and not idempotency_key:
            idempotency_key = uuid.uuid4().hex

        last_exc: Exception | None = None
        for attempt in range(self.max_retries + 1):
            self._limiter.acquire()
            try:
                resp = self.session.request(
                    method=method.upper(),
                    url=url,
                    params=params,
                    json=json_body,
                    headers=self._headers(idempotency_key if is_write else None),
                    timeout=self.timeout,
                )
            except (requests.Timeout, requests.ConnectionError) as exc:
                last_exc = exc
                logger.warning("TMS %s %s network error (attempt %d/%d): %s", method, path, attempt + 1, self.max_retries + 1, exc)
                if is_write and verify_fn is not None:
                    try:
                        verified = verify_fn()
                        if verified is not None:
                            logger.info("TMS write %s verified as already applied after timeout", path)
                            return verified
                    except Exception as verify_exc:
                        logger.debug("TMS verify-after-timeout failed for %s: %s", path, verify_exc)
                if attempt < self.max_retries:
                    time.sleep(min(8.0, 0.5 * (2 ** attempt)))
                    continue
                raise TMSError(f"TMS request failed after retries: {exc}") from exc

            if resp.status_code in (401, 403):
                raise TMSAuthError(f"TMS authentication failed ({resp.status_code})")

            if resp.status_code == 429:
                retry_after_raw = resp.headers.get("Retry-After", "2")
                try:
                    wait = min(10.0, float(retry_after_raw))
                except ValueError:
                    wait = 2.0
                logger.warning("TMS rate limit 429 on %s %s; waiting %.2fs", method, path, wait)
                if attempt < self.max_retries:
                    time.sleep(wait)
                    continue
                raise TMSRateLimitError("TMS rate limit exceeded after retries")

            if 500 <= resp.status_code < 600:
                logger.warning("TMS %s %s returned %d (attempt %d/%d)", method, path, resp.status_code, attempt + 1, self.max_retries + 1)
                if is_write and verify_fn is not None:
                    try:
                        verified = verify_fn()
                        if verified is not None:
                            return verified
                    except Exception as verify_exc:
                        logger.debug("TMS verify-after-timeout failed for %s: %s", path, verify_exc)
                if attempt < self.max_retries:
                    time.sleep(min(8.0, 0.5 * (2 ** attempt)))
                    continue
                raise TMSError(f"TMS server error {resp.status_code}: {resp.text[:200]}")

            if 400 <= resp.status_code < 500:
                try:
                    detail = resp.json()
                except ValueError:
                    detail = {"error": resp.text[:200]}
                raise TMSError(f"TMS client error {resp.status_code}: {detail}")

            if not resp.text:
                return {"ok": True, "status_code": resp.status_code}
            try:
                return resp.json()
            except ValueError as exc:
                raise TMSError(f"Invalid JSON from TMS {path}") from exc

        raise TMSError(f"TMS request failed: {last_exc}")

    # ---------------- Read Endpoints ----------------

    def create_sandbox_tenant(self, name: str) -> dict[str, Any]:
        """POST /v1/sandbox/tenants {"name"}"""
        return self._request("POST", "/v1/sandbox/tenants", json_body={"name": name})

    def get_ndr_page(self, status: str = "open", page: int = 1, per_page: int = 50, awb: str | None = None) -> dict[str, Any]:
        """GET /v1/ndr?status=open|closed&page=1&per_page=50"""
        if self.mock_mode:
            items = list(_MOCK_BACKEND.shipments.values())
            if awb:
                items = [s for s in items if s.get("awb") == awb]
            return {"items": items[(page - 1) * per_page : page * per_page], "page": page, "per_page": per_page, "next_page": None}
        params: dict[str, Any] = {"status": status, "page": page, "per_page": per_page}
        if awb:
            params["awb"] = awb
        return self._request("GET", "/v1/ndr", params=params)

    def fetch_all_ndrs(self, status: str = "open", max_pages: int = 50) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        page = 1
        while page <= max_pages:
            data = self.get_ndr_page(status=status, page=page, per_page=50)
            items = data.get("items") or data.get("data") or data.get("events") or []
            results.extend(items)
            next_page = data.get("next_page")
            if not next_page:
                break
            page = int(next_page) if isinstance(next_page, int) else page + 1
        return results

    def get_shipment(self, awb: str) -> dict[str, Any]:
        """GET /v1/shipments/{awb}"""
        if self.mock_mode:
            if awb in _MOCK_BACKEND.shipments:
                return _MOCK_BACKEND.shipments[awb]
            return {
                "awb": awb,
                "status": "ndr_open",
                "timeline": [],
                "reason_code": "CUSTOMER_NOT_REACHABLE",
                "customer": {"name": "Customer", "phone": "9000000000", "preferred_language": "en"},
                "address": {"line1": "Unknown", "city": "Mumbai", "pincode": "400001"},
                "brand": "DemoBrand",
                "payment_mode": "COD",
                "cod_amount": 499,
            }
        return self._request("GET", f"/v1/shipments/{awb}")

    def check_pincode(self, pincode: str) -> dict[str, Any]:
        """GET /v1/pincodes/{pincode}"""
        pin = re.sub(r"\D", "", str(pincode or ""))
        if len(pin) != 6 or pin.startswith("0"):
            return {"pincode": str(pincode), "serviceable": False, "reason": "Pincode must be a valid 6-digit number."}
        if self.mock_mode:
            # In mock mode, accept valid 6-digit Indian pincodes (100000-899999)
            serviceable = pin[0] in "12345678"
            return {"pincode": pin, "serviceable": serviceable, "cod_available": serviceable, "mode": "mock"}
        try:
            data = self._request("GET", f"/v1/pincodes/{pin}")
            serviceable = bool(data.get("serviceable", data.get("available", False)))
            return {**data, "pincode": pin, "serviceable": serviceable}
        except TMSError as exc:
            logger.warning("Pincode check failed for %s: %s", pin, exc)
            return {"pincode": pin, "serviceable": False, "error": str(exc)}

    # ---------------- Write Endpoints (Idempotent) ----------------

    def _mock_write(self, action: str, awb: str, payload: dict[str, Any], idempotency_key: str) -> dict[str, Any]:
        def _apply():
            if idempotency_key in _MOCK_BACKEND.idempotency_store:
                return _MOCK_BACKEND.idempotency_store[idempotency_key]
            resp = {"ok": True, "action": action, "awb": awb, "payload": payload, "idempotency_key": idempotency_key, "deduplicated": False}
            _MOCK_BACKEND.idempotency_store[idempotency_key] = {**resp, "deduplicated": True}
            _MOCK_BACKEND.applied_writes.append({"action": action, "awb": awb, "payload": payload, "idempotency_key": idempotency_key})
            return resp

        if idempotency_key in _MOCK_BACKEND.idempotency_store:
            return _MOCK_BACKEND.idempotency_store[idempotency_key]

        fault = _MOCK_BACKEND._maybe_inject_fault(apply_fn=_apply)
        if fault is not None:
            raise TMSError(f"Simulated TMS HTTP {fault}")
        return _apply()

    def schedule_reattempt(self, awb: str, date_str: str, slot: str, note: str = "", idempotency_key: str | None = None) -> dict[str, Any]:
        """POST /v1/shipments/{awb}/reattempt"""
        idem = idempotency_key or f"reattempt-{awb}-{date_str}-{slot}"
        payload = {"date": date_str, "slot": slot, "note": note or "Customer confirmed via NDR Rescue"}
        if self.mock_mode:
            return self._mock_write("reattempt", awb, payload, idem)

        def _verify():
            ship = self.get_shipment(awb)
            for evt in ship.get("timeline", []) or []:
                if evt.get("type") in ("reattempt", "reattempt_scheduled") and evt.get("date") == date_str and evt.get("slot") == slot:
                    return {"ok": True, "verified": True, "awb": awb, "action": "reattempt"}
            return None

        return self._request("POST", f"/v1/shipments/{awb}/reattempt", json_body=payload, idempotency_key=idem, verify_fn=_verify)

    def update_address(self, awb: str, line1: str, landmark: str, city: str, pincode: str, idempotency_key: str | None = None) -> dict[str, Any]:
        """POST /v1/shipments/{awb}/address"""
        idem = idempotency_key or f"address-{awb}-{pincode}"
        payload = {"line1": line1, "landmark": landmark, "city": city, "pincode": pincode}
        if self.mock_mode:
            return self._mock_write("address_update", awb, payload, idem)

        def _verify():
            ship = self.get_shipment(awb)
            addr = ship.get("address") or {}
            if addr.get("pincode") == pincode and addr.get("line1") == line1:
                return {"ok": True, "verified": True, "awb": awb, "action": "address_update"}
            return None

        return self._request("POST", f"/v1/shipments/{awb}/address", json_body=payload, idempotency_key=idem, verify_fn=_verify)

    def convert_to_prepaid(self, awb: str, idempotency_key: str | None = None) -> dict[str, Any]:
        """POST /v1/shipments/{awb}/payment-mode"""
        idem = idempotency_key or f"prepaid-{awb}"
        payload = {"mode": "prepaid"}
        if self.mock_mode:
            return self._mock_write("prepaid", awb, payload, idem)

        def _verify():
            ship = self.get_shipment(awb)
            if str(ship.get("payment_mode", "")).lower() == "prepaid":
                return {"ok": True, "verified": True, "awb": awb, "action": "prepaid"}
            return None

        return self._request("POST", f"/v1/shipments/{awb}/payment-mode", json_body=payload, idempotency_key=idem, verify_fn=_verify)

    def mark_rto(self, awb: str, reason: str, idempotency_key: str | None = None) -> dict[str, Any]:
        """POST /v1/shipments/{awb}/rto"""
        idem = idempotency_key or f"rto-{awb}"
        payload = {"reason": reason}
        if self.mock_mode:
            return self._mock_write("rto", awb, payload, idem)
        return self._request("POST", f"/v1/shipments/{awb}/rto", json_body=payload, idempotency_key=idem)

    def opt_out(self, awb: str, idempotency_key: str | None = None) -> dict[str, Any]:
        """POST /v1/shipments/{awb}/opt-out"""
        idem = idempotency_key or f"optout-{awb}"
        if self.mock_mode:
            return self._mock_write("opt_out", awb, {}, idem)
        return self._request("POST", f"/v1/shipments/{awb}/opt-out", json_body={}, idempotency_key=idem)

    def create_sandbox_ndr(self, reason_code: str, language: str = "en", customer_name: str = "Test Customer") -> dict[str, Any]:
        """POST /v1/sandbox/ndr"""
        return self._request(
            "POST",
            "/v1/sandbox/ndr",
            json_body={"reason_code": reason_code, "language": language, "customer_name": customer_name},
        )
