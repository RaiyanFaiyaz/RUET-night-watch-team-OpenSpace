"""Exact keyword definitions, enums, and schema constants from the Night Watch specification."""

from __future__ import annotations

from dataclasses import dataclass
from typing import FrozenSet, Optional, Tuple


# Event types (Problem Statement §7.3 & Rule Language §2)
MONEY_IN_TYPES: FrozenSet[str] = frozenset({"SALARY_CREDIT", "REMITTANCE_IN"})
MONEY_OUT_TYPES: FrozenSet[str] = frozenset({"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"})
MONEY_TYPES: FrozenSet[str] = MONEY_IN_TYPES | MONEY_OUT_TYPES

RULE_EVENT_TYPES: FrozenSet[str] = frozenset(
    {
        "LOGIN",
        "DEVICE_CHANGE",
        "SIM_SWAP",
        "PASSWORD_RESET",
        "BENEFICIARY_ADD",
        "TRANSFER",
        "MFS_CASHOUT",
        "CARD_TXN",
        "BILL_PAY",
        "SALARY_CREDIT",
        "REMITTANCE_IN",
        "ANALYST_VERDICT",
    }
)

ALL_EVENT_TYPES: FrozenSet[str] = RULE_EVENT_TYPES | frozenset(
    {"SESSION_START", "SESSION_END", "RULES_UPDATE"}
)

# Enums (Problem Statement §7.4, §7.5, §8.3)
RAILS: FrozenSet[str] = frozenset({"NPSB", "BEFTN", "RTGS", "INTERNAL"})
ENTRY_MODES: FrozenSet[str] = frozenset({"ONLINE", "POS"})
VERDICTS: FrozenSet[str] = frozenset({"FRAUD", "LEGIT"})
SEGMENTS: FrozenSet[str] = frozenset(
    {"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"}
)
AGE_BANDS: FrozenSet[str] = frozenset({"18-25", "26-35", "36-45", "46-59", "60+"})

DECISIONS: FrozenSet[str] = frozenset({"APPROVE", "HOLD", "DECLINE"})
FRAUD_REASONS: FrozenSet[str] = frozenset(
    {
        "ACCOUNT_TAKEOVER",
        "MULE_ACTIVITY",
        "SOCIAL_ENGINEERING_SCAM",
        "CARD_TESTING",
        "DORMANT_REACTIVATION",
        "NONE",
    }
)

# Exact 36 event.* keywords from Rule Language §2
EVENT_FIELD_KEYWORDS: FrozenSet[str] = frozenset(
    {
        "event.type",
        "event.amount",
        "event.account_id",
        "event.customer.id",
        "event.customer.segment",
        "event.customer.age_band",
        "event.customer.account_age_days",
        "event.customer.last_active_days",
        "event.customer.avg_monthly_out",
        "event.customer.home_geo",
        "event.geo",
        "event.device_id",
        "event.rail",
        "event.memo",
        "event.counterparty.account_id",
        "event.counterparty.bank",
        "event.counterparty.name",
        "event.counterparty.first_seen",
        "event.agent_id",
        "event.card_id",
        "event.merchant.id",
        "event.merchant.category",
        "event.merchant.country",
        "event.entry_mode",
        "event.biller_category",
        "event.source",
        "event.source_country",
        "event.success",
        "event.old_device_id",
        "event.new_device_id",
        "event.method",
        "event.beneficiary.account_id",
        "event.beneficiary.bank",
        "event.beneficiary.name",
        "event.ref_seq",
        "event.verdict",
    }
)

# Exact 8 built-in fact keywords from Rule Language §2
BUILTIN_FACT_KEYWORDS: FrozenSet[str] = frozenset(
    {
        "account.balance",
        "txn.hour",
        "txn.geo_is_home",
        "txn.amount_pct_of_monthly_avg",
        "counterparty.is_new",
        "counterparty.first_seen_days",
        "counterparty.confirmed_fraud",
        "counterparty.mins_since_beneficiary_add",
    }
)


@dataclass(frozen=True)
class FeatureSpec:
    name: str
    kind: str  # "count", "distinct_count", "sum", "max", "mins_since", "latest_field"
    event_types: Tuple[str, ...]
    key_path: str  # dotted path on event (e.g. "account_id", "customer.id", "card_id", "device_id", "counterparty.account_id")
    window_minutes: Optional[int] = None
    include_current: bool = False
    empty_value: Optional[int] = 0  # 0 or None (MISSING)
    target_field: Optional[str] = None
    filter_kind: Optional[str] = None  # None, "amount_gte_10000", "amount_lte_100", "success_false", "success_true", "first_seen_missing"


def _build_feature_specs() -> dict[str, FeatureSpec]:
    specs: dict[str, FeatureSpec] = {}

    def add(spec: FeatureSpec) -> None:
        specs[spec.name] = spec

    add(FeatureSpec("f.agents_90m", "distinct_count", ("MFS_CASHOUT",), "account_id", 90, True, 0, target_field="agent_id"))
    add(FeatureSpec("f.bills_20m", "count", ("BILL_PAY",), "account_id", 20, False, 0))
    add(FeatureSpec("f.card_30m", "count", ("CARD_TXN",), "card_id", 30, False, 0))
    add(FeatureSpec("f.card_cnt_5m", "count", ("CARD_TXN",), "card_id", 5, False, 0))
    add(FeatureSpec("f.card_count_10m", "count", ("CARD_TXN",), "card_id", 10, False, 0))
    add(FeatureSpec("f.card_max_120m", "max", ("CARD_TXN",), "card_id", 120, True, None, target_field="amount"))
    add(FeatureSpec("f.card_max_30m", "max", ("CARD_TXN",), "card_id", 30, False, None, target_field="amount"))
    add(FeatureSpec("f.card_txn_15m", "count", ("CARD_TXN",), "card_id", 15, False, 0))
    add(FeatureSpec("f.cash_count_60m", "count", ("MFS_CASHOUT",), "customer.id", 60, False, 0))
    add(FeatureSpec("f.cash_max_45m", "max", ("MFS_CASHOUT",), "account_id", 45, False, None, target_field="amount"))
    add(FeatureSpec("f.cashouts_10m", "count", ("MFS_CASHOUT",), "account_id", 10, False, 0))
    add(FeatureSpec("f.cp_senders_30m", "distinct_count", ("TRANSFER",), "counterparty.account_id", 30, True, 0, target_field="account_id"))
    add(FeatureSpec("f.cust_amt_60m", "sum", ("TRANSFER", "LOGIN"), "customer.id", 60, False, 0, target_field="amount"))
    add(FeatureSpec("f.dev_big_60m", "count", ("TRANSFER", "MFS_CASHOUT"), "device_id", 60, False, 0, filter_kind="amount_gte_10000"))
    add(FeatureSpec("f.dev_fail_30m", "count", ("LOGIN",), "device_id", 30, False, 0, filter_kind="success_false"))
    add(FeatureSpec("f.dev_people_60m", "distinct_count", ("LOGIN", "TRANSFER"), "device_id", 60, False, 0, target_field="customer.id"))
    add(FeatureSpec("f.devices_60m", "distinct_count", ("LOGIN",), "customer.id", 60, False, 0, target_field="device_id"))
    add(FeatureSpec("f.failed_25m", "count", ("LOGIN",), "customer.id", 25, False, 0, filter_kind="success_false"))

    for n in (20, 30, 45, 60):
        add(FeatureSpec(f"f.failed_logins_{n}m", "count", ("LOGIN",), "customer.id", n, False, 0, filter_kind="success_false"))

    add(FeatureSpec("f.last_memo", "latest_field", ("TRANSFER",), "account_id", None, False, None, target_field="memo"))
    add(FeatureSpec("f.last_out_memo", "latest_field", ("TRANSFER", "MFS_CASHOUT"), "account_id", None, False, None, target_field="memo"))
    add(FeatureSpec("f.last_reset_method", "latest_field", ("PASSWORD_RESET",), "customer.id", None, False, None, target_field="method"))

    add(FeatureSpec("f.mins_since_device_change", "mins_since", ("DEVICE_CHANGE",), "customer.id", None, False, None))
    add(FeatureSpec("f.mins_since_fail", "mins_since", ("LOGIN",), "customer.id", None, False, None, filter_kind="success_false"))
    add(FeatureSpec("f.mins_since_login", "mins_since", ("LOGIN",), "customer.id", None, False, None, filter_kind="success_true"))
    add(FeatureSpec("f.mins_since_out", "mins_since", ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"), "account_id", None, False, None))
    add(FeatureSpec("f.mins_since_reset", "mins_since", ("PASSWORD_RESET",), "customer.id", None, False, None))
    add(FeatureSpec("f.mins_since_sim_swap", "mins_since", ("SIM_SWAP",), "customer.id", None, False, None))

    add(FeatureSpec("f.new_device", "latest_field", ("DEVICE_CHANGE",), "customer.id", None, False, None, target_field="new_device_id"))
    add(FeatureSpec("f.out_cnt_60m", "count", ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"), "account_id", 60, False, 0))

    for n in (10, 15, 20, 25, 30):
        add(FeatureSpec(f"f.out_count_{n}m", "count", ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"), "account_id", n, False, 0))

    add(FeatureSpec("f.out_new_sum_90m", "sum", ("TRANSFER",), "account_id", 90, False, 0, target_field="amount", filter_kind="first_seen_missing"))
    add(FeatureSpec("f.out_sum_30m_inc", "sum", ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"), "account_id", 30, True, 0, target_field="amount"))

    for n in (15, 30, 60, 90):
        add(FeatureSpec(f"f.out_sum_{n}m", "sum", ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"), "account_id", n, False, 0, target_field="amount"))

    add(FeatureSpec("f.payers_60m", "distinct_count", ("TRANSFER",), "counterparty.account_id", 60, False, 0, target_field="account_id"))
    add(FeatureSpec("f.senders_15m", "distinct_count", ("TRANSFER",), "counterparty.account_id", 15, True, 0, target_field="account_id"))
    add(FeatureSpec("f.senders_to_cp_60m", "distinct_count", ("TRANSFER",), "counterparty.account_id", 60, True, 0, target_field="account_id"))
    add(FeatureSpec("f.small_card_10m", "count", ("CARD_TXN",), "card_id", 10, False, 0, filter_kind="amount_lte_100"))
    add(FeatureSpec("f.tr_max_60m", "max", ("TRANSFER",), "account_id", 60, False, None, target_field="amount"))

    return specs


FEATURE_SPECS: dict[str, FeatureSpec] = _build_feature_specs()
FEATURE_KEYWORDS: FrozenSet[str] = frozenset(FEATURE_SPECS.keys())
ALL_FACT_KEYWORDS: FrozenSet[str] = EVENT_FIELD_KEYWORDS | BUILTIN_FACT_KEYWORDS | FEATURE_KEYWORDS
