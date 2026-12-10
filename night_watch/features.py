"""Built-in fact and feature computation over session history."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional, Sequence

from .evaluator import MISSING, json_type_tag
from .keywords import (
    BUILTIN_FACT_KEYWORDS,
    EVENT_FIELD_KEYWORDS,
    FEATURE_KEYWORDS,
    FEATURE_SPECS,
    MONEY_OUT_TYPES,
)

DHAKA_TZ = timezone(timedelta(hours=6))


def parse_dhaka_ts(ts_str: str) -> datetime:
    """Parse YYYY-MM-DDTHH:MM:SS+06:00 into an aware Dhaka datetime."""
    dt = datetime.fromisoformat(ts_str)
    if dt.utcoffset() != timedelta(hours=6):
        dt = dt.astimezone(DHAKA_TZ)
    return dt


@dataclass(frozen=True)
class HistoryEntry:
    seq: int
    ts_sec: int
    dt_dhaka: datetime
    event: dict[str, Any]


def get_dotted_path(obj: dict[str, Any], path: str) -> Any:
    """Read a dotted path from a dict, returning MISSING if absent or null."""
    cur: Any = obj
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return MISSING
        cur = cur[part]
        if cur is None:
            return MISSING
    return cur


def _passes_filter(ev: dict[str, Any], filter_kind: Optional[str]) -> bool:
    if filter_kind is None:
        return True
    if filter_kind == "amount_gte_10000":
        amt = get_dotted_path(ev, "amount")
        return amt is not MISSING and json_type_tag(amt) == "int" and amt >= 10000
    if filter_kind == "amount_lte_100":
        amt = get_dotted_path(ev, "amount")
        return amt is not MISSING and json_type_tag(amt) == "int" and amt <= 100
    if filter_kind == "success_false":
        s = get_dotted_path(ev, "success")
        return isinstance(s, bool) and s is False
    if filter_kind == "success_true":
        s = get_dotted_path(ev, "success")
        return isinstance(s, bool) and s is True
    if filter_kind == "first_seen_missing":
        return get_dotted_path(ev, "counterparty.first_seen") is MISSING
    return False


class FactContext:
    """Computes and caches event fields, built-in facts, and features for one event."""

    def __init__(
        self,
        event: dict[str, Any],
        dt_dhaka: datetime,
        ts_sec: int,
        account_balance: Optional[int],
        confirmed_fraud_payees: set[str],
        history: Sequence[HistoryEntry],
    ) -> None:
        self.event = event
        self.dt_dhaka = dt_dhaka
        self.ts_sec = ts_sec
        self.account_balance = account_balance
        self.confirmed_fraud_payees = confirmed_fraud_payees
        self.history = history
        self._cache: dict[str, Any] = {}

    def get(self, keyword: str) -> Any:
        if keyword in self._cache:
            return self._cache[keyword]
        val = self._compute(keyword)
        self._cache[keyword] = val
        return val

    def _compute(self, keyword: str) -> Any:
        if keyword in EVENT_FIELD_KEYWORDS:
            return get_dotted_path(self.event, keyword[len("event.") :])
        if keyword in BUILTIN_FACT_KEYWORDS:
            return self._compute_builtin(keyword)
        if keyword in FEATURE_KEYWORDS:
            return self._compute_feature(keyword)
        return MISSING

    def _compute_builtin(self, keyword: str) -> Any:
        ev = self.event
        ev_type = ev.get("type")
        is_money_out = ev_type in MONEY_OUT_TYPES

        if keyword == "account.balance":
            return self.account_balance if (is_money_out and self.account_balance is not None) else MISSING

        if keyword == "txn.hour":
            return self.dt_dhaka.hour if is_money_out else MISSING

        if keyword == "txn.geo_is_home":
            if not is_money_out:
                return MISSING
            geo = get_dotted_path(ev, "geo")
            home_geo = get_dotted_path(ev, "customer.home_geo")
            if geo is MISSING or home_geo is MISSING:
                return MISSING
            return isinstance(geo, str) and isinstance(home_geo, str) and geo == home_geo

        if keyword == "txn.amount_pct_of_monthly_avg":
            if not is_money_out:
                return MISSING
            amt = get_dotted_path(ev, "amount")
            avg = get_dotted_path(ev, "customer.avg_monthly_out")
            if amt is MISSING or avg is MISSING:
                return MISSING
            return (amt * 100) // max(1, avg)

        if keyword == "counterparty.is_new":
            if ev_type != "TRANSFER":
                return MISSING
            cp = ev.get("counterparty")
            if not isinstance(cp, dict) or "first_seen" not in cp:
                return MISSING
            return cp["first_seen"] is None

        if keyword == "counterparty.first_seen_days":
            if ev_type != "TRANSFER":
                return MISSING
            first_seen = get_dotted_path(ev, "counterparty.first_seen")
            if first_seen is MISSING or not isinstance(first_seen, str):
                return MISSING
            fs_date = date.fromisoformat(first_seen)
            return (self.dt_dhaka.date() - fs_date).days

        if keyword == "counterparty.confirmed_fraud":
            if ev_type != "TRANSFER":
                return MISSING
            cp_acc = get_dotted_path(ev, "counterparty.account_id")
            if cp_acc is MISSING or not isinstance(cp_acc, str):
                return MISSING
            return cp_acc in self.confirmed_fraud_payees

        if keyword == "counterparty.mins_since_beneficiary_add":
            if ev_type != "TRANSFER":
                return MISSING
            cust_id = get_dotted_path(ev, "customer.id")
            cp_acc = get_dotted_path(ev, "counterparty.account_id")
            if cust_id is MISSING or cp_acc is MISSING:
                return MISSING
            cust_tag = (json_type_tag(cust_id), cust_id)
            cp_tag = (json_type_tag(cp_acc), cp_acc)
            latest_ts: Optional[int] = None
            for entry in reversed(self.history):
                if entry.event.get("type") != "BENEFICIARY_ADD":
                    continue
                e_cust = get_dotted_path(entry.event, "customer.id")
                e_ben = get_dotted_path(entry.event, "beneficiary.account_id")
                if e_cust is MISSING or e_ben is MISSING:
                    continue
                if (json_type_tag(e_cust), e_cust) == cust_tag and (json_type_tag(e_ben), e_ben) == cp_tag:
                    latest_ts = entry.ts_sec
                    break
            if latest_ts is None:
                return MISSING
            return (self.ts_sec - latest_ts) // 60

        return MISSING

    def _compute_feature(self, keyword: str) -> Any:
        spec = FEATURE_SPECS[keyword]
        curr_key = get_dotted_path(self.event, spec.key_path)
        if curr_key is MISSING:
            return MISSING
        curr_key_tagged = (json_type_tag(curr_key), curr_key)
        if curr_key_tagged[0] is None:
            return MISSING

        min_ts = (self.ts_sec - spec.window_minutes * 60) if spec.window_minutes is not None else None
        max_ts = self.ts_sec

        candidates: list[HistoryEntry] = []

        def check_and_add(entry: HistoryEntry) -> None:
            if entry.event.get("type") not in spec.event_types:
                return
            if min_ts is not None and not (min_ts <= entry.ts_sec <= max_ts):
                return
            ekey = get_dotted_path(entry.event, spec.key_path)
            if ekey is MISSING:
                return
            if (json_type_tag(ekey), ekey) != curr_key_tagged:
                return
            if not _passes_filter(entry.event, spec.filter_kind):
                return
            candidates.append(entry)

        for entry in self.history:
            check_and_add(entry)

        if spec.include_current:
            check_and_add(
                HistoryEntry(
                    seq=self.event.get("seq", 0),
                    ts_sec=self.ts_sec,
                    dt_dhaka=self.dt_dhaka,
                    event=self.event,
                )
            )

        if spec.kind == "count":
            return len(candidates)

        if spec.kind == "distinct_count":
            distinct: set[tuple[str, Any]] = set()
            assert spec.target_field is not None
            for entry in candidates:
                val = get_dotted_path(entry.event, spec.target_field)
                if val is MISSING:
                    continue
                tag = json_type_tag(val)
                if tag is not None:
                    distinct.add((tag, val))
            return len(distinct)

        if spec.kind == "sum":
            total = 0
            assert spec.target_field is not None
            for entry in candidates:
                val = get_dotted_path(entry.event, spec.target_field)
                if val is not MISSING and json_type_tag(val) == "int":
                    total += val
            return total

        if spec.kind == "max":
            best: Optional[int] = None
            assert spec.target_field is not None
            for entry in candidates:
                val = get_dotted_path(entry.event, spec.target_field)
                if val is not MISSING and json_type_tag(val) == "int":
                    if best is None or val > best:
                        best = val
            return best if best is not None else MISSING

        if spec.kind == "mins_since":
            if not candidates:
                return MISSING
            latest = candidates[-1]
            return (self.ts_sec - latest.ts_sec) // 60

        if spec.kind == "latest_field":
            if not candidates:
                return MISSING
            assert spec.target_field is not None
            latest = candidates[-1]
            return get_dotted_path(latest.event, spec.target_field)

        return MISSING
