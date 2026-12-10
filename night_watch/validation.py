"""Strict request schema validation for Night Watch /decide endpoint."""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any, Optional

from .keywords import (
    AGE_BANDS,
    ALL_EVENT_TYPES,
    ENTRY_MODES,
    MONEY_TYPES,
    RAILS,
    SEGMENTS,
    VERDICTS,
)

_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class ValidationError(Exception):
    """Raised on 400 validation errors without mutating session state."""

    def __init__(self, status: int, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.status = status
        self.code = code


def _is_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _is_nonempty_str(val: Any) -> bool:
    return isinstance(val, str) and len(val) > 0


def _is_valid_ts(val: Any) -> bool:
    if not isinstance(val, str) or not _TS_RE.match(val):
        return False
    try:
        datetime.fromisoformat(val)
        return True
    except ValueError:
        return False


def _is_valid_date(val: Any) -> bool:
    if not isinstance(val, str) or not _DATE_RE.match(val):
        return False
    try:
        date.fromisoformat(val)
        return True
    except ValueError:
        return False


def _require_field(obj: dict[str, Any], key: str) -> Any:
    if key not in obj or obj[key] is None:
        raise ValidationError(400, "MISSING_FIELD", f"Missing required field: {key}")
    return obj[key]


def _require_nonempty_str(obj: dict[str, Any], key: str) -> str:
    val = _require_field(obj, key)
    if not _is_nonempty_str(val):
        raise ValidationError(400, "INVALID_FIELD", f"Expected non-empty string for {key}")
    return val


def _require_str(obj: dict[str, Any], key: str) -> str:
    val = _require_field(obj, key)
    if not isinstance(val, str):
        raise ValidationError(400, "INVALID_FIELD", f"Expected string for {key}")
    return val


def _require_int(obj: dict[str, Any], key: str, min_val: Optional[int] = None) -> int:
    val = _require_field(obj, key)
    if not _is_int(val):
        raise ValidationError(400, "INVALID_FIELD", f"Expected integer for {key}")
    if min_val is not None and val < min_val:
        raise ValidationError(400, "INVALID_FIELD", f"Expected integer >= {min_val} for {key}")
    return val


def _require_dict(obj: dict[str, Any], key: str) -> dict[str, Any]:
    val = _require_field(obj, key)
    if not isinstance(val, dict):
        raise ValidationError(400, "INVALID_FIELD", f"Expected object for {key}")
    return val


def _validate_customer(event: dict[str, Any]) -> None:
    cust = _require_dict(event, "customer")
    _require_nonempty_str(cust, "id")
    seg = _require_nonempty_str(cust, "segment")
    if seg not in SEGMENTS:
        raise ValidationError(400, "INVALID_FIELD", f"Unknown customer.segment: {seg}")
    age_band = _require_nonempty_str(cust, "age_band")
    if age_band not in AGE_BANDS:
        raise ValidationError(400, "INVALID_FIELD", f"Unknown customer.age_band: {age_band}")
    _require_int(cust, "account_age_days", min_val=0)
    _require_int(cust, "last_active_days", min_val=0)
    _require_int(cust, "avg_monthly_out", min_val=0)
    _require_nonempty_str(cust, "home_geo")


def _validate_optional_memo(event: dict[str, Any]) -> None:
    if "memo" in event and event["memo"] is not None:
        if not isinstance(event["memo"], str):
            raise ValidationError(400, "INVALID_FIELD", "memo must be a string or null")


def _validate_session_start(event: dict[str, Any]) -> None:
    if event["seq"] != 1:
        raise ValidationError(400, "INVALID_FIELD", "SESSION_START must have seq=1")
    cfg = _require_dict(event, "config")
    ns = _require_field(cfg, "night_start")
    ne = _require_field(cfg, "night_end")
    if not _is_valid_ts(ns) or not _is_valid_ts(ne):
        raise ValidationError(400, "INVALID_FIELD", "Invalid night_start or night_end timestamp")
    _require_int(cfg, "hold_capacity_per_hour", min_val=0)
    _require_int(cfg, "gap_timeout_ms", min_val=0)

    accounts = _require_field(cfg, "accounts")
    if not isinstance(accounts, list):
        raise ValidationError(400, "INVALID_FIELD", "config.accounts must be a list")
    for acc in accounts:
        if not isinstance(acc, dict):
            raise ValidationError(400, "INVALID_FIELD", "Each account must be an object")
        _require_nonempty_str(acc, "account_id")
        _require_nonempty_str(acc, "customer_id")
        _require_int(acc, "balance", min_val=0)

    _require_dict(cfg, "rules")


def validate_event_envelope_and_fields(event: Any) -> str:
    """Validate JSON object, envelope, event type, and type-specific fields.

    Returns the validated event type. Raises ValidationError on 400 errors.
    Session existence and account existence are checked separately by the engine.
    """
    if not isinstance(event, dict):
        raise ValidationError(400, "MALFORMED_JSON", "Request body must be a JSON object")

    _require_nonempty_str(event, "session_id")
    _require_int(event, "seq", min_val=1)
    ev_type = _require_field(event, "type")
    if not isinstance(ev_type, str):
        raise ValidationError(400, "INVALID_FIELD", "type must be a string")
    if ev_type not in ALL_EVENT_TYPES:
        raise ValidationError(400, "UNKNOWN_TYPE", f"Unknown event type: {ev_type}")

    ts = _require_field(event, "ts")
    received_at = _require_field(event, "received_at")
    if not _is_valid_ts(ts):
        raise ValidationError(400, "INVALID_FIELD", f"Invalid ts timestamp: {ts}")
    if not _is_valid_ts(received_at):
        raise ValidationError(400, "INVALID_FIELD", f"Invalid received_at timestamp: {received_at}")

    if ev_type == "SESSION_START":
        _validate_session_start(event)
        return ev_type

    if ev_type == "SESSION_END":
        return ev_type

    if ev_type == "RULES_UPDATE":
        _require_dict(event, "rules")
        return ev_type

    if ev_type == "ANALYST_VERDICT":
        _require_int(event, "ref_seq", min_val=1)
        verdict = _require_nonempty_str(event, "verdict")
        if verdict not in VERDICTS:
            raise ValidationError(400, "INVALID_FIELD", f"Unknown verdict: {verdict}")
        return ev_type

    # All remaining types require customer block
    _validate_customer(event)

    if ev_type == "SIM_SWAP":
        return ev_type

    if ev_type == "LOGIN":
        _require_nonempty_str(event, "device_id")
        _require_nonempty_str(event, "geo")
        success = _require_field(event, "success")
        if not isinstance(success, bool):
            raise ValidationError(400, "INVALID_FIELD", "LOGIN success must be boolean")
        return ev_type

    if ev_type == "DEVICE_CHANGE":
        _require_nonempty_str(event, "old_device_id")
        _require_nonempty_str(event, "new_device_id")
        return ev_type

    if ev_type == "PASSWORD_RESET":
        _require_nonempty_str(event, "device_id")
        _require_nonempty_str(event, "method")
        return ev_type

    if ev_type == "BENEFICIARY_ADD":
        ben = _require_dict(event, "beneficiary")
        _require_nonempty_str(ben, "account_id")
        _require_nonempty_str(ben, "bank")
        _require_nonempty_str(ben, "name")
        return ev_type

    # Money events
    if ev_type in MONEY_TYPES:
        _require_nonempty_str(event, "account_id")
        _require_int(event, "amount", min_val=1)

    if ev_type == "SALARY_CREDIT":
        _require_nonempty_str(event, "source")
        return ev_type

    if ev_type == "REMITTANCE_IN":
        _require_nonempty_str(event, "source_country")
        return ev_type

    if ev_type == "BILL_PAY":
        _require_nonempty_str(event, "biller_category")
        return ev_type

    if ev_type == "CARD_TXN":
        _require_nonempty_str(event, "card_id")
        merch = _require_dict(event, "merchant")
        _require_nonempty_str(merch, "id")
        _require_nonempty_str(merch, "category")
        _require_nonempty_str(merch, "country")
        mode = _require_nonempty_str(event, "entry_mode")
        if mode not in ENTRY_MODES:
            raise ValidationError(400, "INVALID_FIELD", f"Unknown entry_mode: {mode}")
        return ev_type

    if ev_type == "MFS_CASHOUT":
        _require_nonempty_str(event, "agent_id")
        _require_nonempty_str(event, "geo")
        _validate_optional_memo(event)
        return ev_type

    if ev_type == "TRANSFER":
        rail = _require_nonempty_str(event, "rail")
        if rail not in RAILS:
            raise ValidationError(400, "INVALID_FIELD", f"Unknown rail: {rail}")
        _require_nonempty_str(event, "device_id")
        _require_nonempty_str(event, "geo")
        cp = _require_dict(event, "counterparty")
        _require_nonempty_str(cp, "account_id")
        _require_nonempty_str(cp, "bank")
        _require_nonempty_str(cp, "name")
        if "first_seen" not in cp:
            raise ValidationError(400, "MISSING_FIELD", "Missing required field: counterparty.first_seen")
        if cp["first_seen"] is not None and not _is_valid_date(cp["first_seen"]):
            raise ValidationError(400, "INVALID_FIELD", "Invalid counterparty.first_seen date")
        _validate_optional_memo(event)
        return ev_type

    raise ValidationError(400, "UNKNOWN_TYPE", f"Unknown event type: {ev_type}")
