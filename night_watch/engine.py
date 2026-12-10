"""Core Night Watch decision engine, ledger, sequencer, and session isolation."""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Optional

from .compiler import CompilationError, CompiledRuleset, compile_ruleset
from .evaluator import MISSING, collect_referenced_facts, eval_condition
from .features import FactContext, HistoryEntry, parse_dhaka_ts
from .keywords import (
    BUILTIN_FACT_KEYWORDS,
    FEATURE_KEYWORDS,
    MONEY_IN_TYPES,
    MONEY_OUT_TYPES,
    MONEY_TYPES,
)
from .validation import ValidationError, validate_event_envelope_and_fields


def canonical_payload(event: dict[str, Any]) -> str:
    """Return canonical JSON representation that distinguishes bools from ints."""
    # received_at is network timing, not part of the event, so it is ignored
    # when deciding whether two deliveries carry the same payload.
    body = {k: v for k, v in event.items() if k != "received_at"}
    return json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _ack_body() -> dict[str, Any]:
    return {
        "decision": "ACK",
        "reason_codes": ["NONE"],
        "matched_rules": [],
        "actions": [],
    }


@dataclass
class AccountState:
    account_id: str
    customer_id: str
    balance: int
    frozen: bool = False


@dataclass
class StoredResult:
    payload_canon: str
    status: int
    body: dict[str, Any]
    event: dict[str, Any]
    decision: Optional[str] = None
    hold_open: bool = False
    account_id: Optional[str] = None
    amount: int = 0
    is_internal: bool = False
    receiver_account_id: Optional[str] = None


@dataclass
class InFlightSlot:
    payload_canon: str
    done: bool = False
    status: int = 200
    body: dict[str, Any] = field(default_factory=dict)


class SessionState:
    """Isolated state for a single banking night (session_id)."""

    def __init__(
        self,
        session_id: str,
        gap_timeout_ms: int,
        hold_capacity_per_hour: int,
        accounts: dict[str, AccountState],
        ruleset: CompiledRuleset,
    ) -> None:
        self.session_id = session_id
        self.gap_timeout_ms = gap_timeout_ms
        self.hold_capacity_per_hour = hold_capacity_per_hour
        self.accounts = accounts
        self.ruleset = ruleset

        self.cond = threading.Condition()
        self.next_seq: int = 2
        self.processed: dict[int, StoredResult] = {}
        self.skipped_seqs: set[int] = set()
        self.in_flight: dict[int, InFlightSlot] = {}
        self.gap_timer_for_seq: Optional[int] = None
        self.gap_deadline: Optional[float] = None

        self.history: list[HistoryEntry] = []
        self.holds_by_hour: dict[str, int] = {}
        self.confirmed_fraud_payees: set[str] = set()

    def handle_event(self, event: dict[str, Any], payload_canon: str) -> tuple[int, dict[str, Any]]:
        seq: int = event["seq"]
        with self.cond:
            # 1. Duplicate or payload mismatch for already-processed seq
            if seq in self.processed:
                rec = self.processed[seq]
                if rec.payload_canon == payload_canon:
                    return rec.status, rec.body
                return 409, {"error": "PAYLOAD_MISMATCH"}

            # 2. Late arrival for a seq that was already skipped/given up
            if seq in self.skipped_seqs or seq < self.next_seq:
                return 409, {"error": "STALE_SEQ"}

            # 3. Concurrent delivery for an in-flight seq
            if seq in self.in_flight:
                slot = self.in_flight[seq]
                if slot.payload_canon != payload_canon:
                    return 409, {"error": "PAYLOAD_MISMATCH"}
                while not slot.done:
                    self.cond.wait()
                return slot.status, slot.body

            # 4. New future/current seq >= next_seq
            slot = InFlightSlot(payload_canon=payload_canon)
            self.in_flight[seq] = slot

            try:
                while True:
                    if seq == self.next_seq:
                        status, body = self._process_in_order(event, payload_canon)
                        slot.status = status
                        slot.body = body
                        slot.done = True
                        self.in_flight.pop(seq, None)
                        self.next_seq += 1
                        self.gap_timer_for_seq = None
                        self.gap_deadline = None
                        self.cond.notify_all()
                        return status, body

                    # Wait for next_seq to arrive or time out
                    if self.gap_timer_for_seq != self.next_seq:
                        self.gap_timer_for_seq = self.next_seq
                        self.gap_deadline = time.monotonic() + (self.gap_timeout_ms / 1000.0)

                    assert self.gap_deadline is not None
                    remaining = self.gap_deadline - time.monotonic()
                    if remaining <= 0:
                        # Give up on EVERY missing seq below the lowest event that is
                        # actually waiting, in one step, so lost events never stack
                        # their gap timeouts (each request must finish within 8 s).
                        lowest = min(self.in_flight) if self.in_flight else seq
                        if lowest > self.next_seq:
                            if lowest - self.next_seq <= 10000:
                                self.skipped_seqs.update(range(self.next_seq, lowest))
                            self.next_seq = lowest
                            self.gap_timer_for_seq = None
                            self.gap_deadline = None
                            self.cond.notify_all()
                            continue
                        # The next seq is itself in flight and about to run; wait briefly.
                        self.cond.wait(timeout=0.01)
                    else:
                        self.cond.wait(timeout=remaining)
            except Exception:
                # Ensure waiter slot is cleaned up on unexpected failure
                if not slot.done:
                    self.in_flight.pop(seq, None)
                    self.cond.notify_all()
                raise

    def _process_in_order(self, event: dict[str, Any], payload_canon: str) -> tuple[int, dict[str, Any]]:
        seq: int = event["seq"]
        ev_type: str = event["type"]
        dt_dhaka = parse_dhaka_ts(event["ts"])
        ts_sec = int(dt_dhaka.timestamp())

        if ev_type == "RULES_UPDATE":
            try:
                new_ruleset = compile_ruleset(event["rules"])
            except CompilationError:
                # Rule Language §1.8: keep previous ruleset, consume seq, return 422
                body = {"error": "COMPILATION_FAILED"}
                self.processed[seq] = StoredResult(
                    payload_canon=payload_canon,
                    status=422,
                    body=body,
                    event=event,
                )
                return 422, body

            self.ruleset = new_ruleset
            body = _ack_body()
            self.history.append(HistoryEntry(seq=seq, ts_sec=ts_sec, dt_dhaka=dt_dhaka, event=event))
            self.processed[seq] = StoredResult(
                payload_canon=payload_canon,
                status=200,
                body=body,
                event=event,
                decision="ACK",
            )
            return 200, body

        if ev_type == "ANALYST_VERDICT":
            self._apply_analyst_verdict(event["ref_seq"], event["verdict"])
            body = _ack_body()
            self.history.append(HistoryEntry(seq=seq, ts_sec=ts_sec, dt_dhaka=dt_dhaka, event=event))
            self.processed[seq] = StoredResult(
                payload_canon=payload_canon,
                status=200,
                body=body,
                event=event,
                decision="ACK",
            )
            return 200, body

        if ev_type not in MONEY_TYPES:
            body = _ack_body()
            self.history.append(HistoryEntry(seq=seq, ts_sec=ts_sec, dt_dhaka=dt_dhaka, event=event))
            self.processed[seq] = StoredResult(
                payload_canon=payload_canon,
                status=200,
                body=body,
                event=event,
                decision="ACK",
            )
            return 200, body

        # Money events: Steps 1-7 (Problem Statement §10.2)
        account_id: str = event["account_id"]
        amount: int = event["amount"]
        acc = self.accounts[account_id]

        # Step 1: Money coming in
        if ev_type in MONEY_IN_TYPES:
            acc.balance += amount
            body = {
                "decision": "APPROVE",
                "reason_codes": ["NONE"],
                "matched_rules": [],
                "actions": [],
                "balance_after": acc.balance,
                "explanation": f"Approved incoming {ev_type} of {amount} Taka into {account_id}.",
            }
            self.history.append(HistoryEntry(seq=seq, ts_sec=ts_sec, dt_dhaka=dt_dhaka, event=event))
            self.processed[seq] = StoredResult(
                payload_canon=payload_canon,
                status=200,
                body=body,
                event=event,
                decision="APPROVE",
                account_id=account_id,
                amount=amount,
            )
            return 200, body

        # Money-out events (MONEY_OUT_TYPES)
        # Step 2: Frozen account
        if acc.frozen:
            body = {
                "decision": "DECLINE",
                "reason_codes": ["ACCOUNT_FROZEN"],
                "matched_rules": [],
                "actions": [],
                "balance_after": acc.balance,
                "explanation": f"Declined {ev_type} of {amount} Taka: account {account_id} is frozen.",
            }
            self.history.append(HistoryEntry(seq=seq, ts_sec=ts_sec, dt_dhaka=dt_dhaka, event=event))
            self.processed[seq] = StoredResult(
                payload_canon=payload_canon,
                status=200,
                body=body,
                event=event,
                decision="DECLINE",
                account_id=account_id,
                amount=amount,
            )
            return 200, body

        # Step 3: Insufficient funds
        if acc.balance < amount:
            body = {
                "decision": "DECLINE",
                "reason_codes": ["INSUFFICIENT_FUNDS"],
                "matched_rules": [],
                "actions": [],
                "balance_after": acc.balance,
                "explanation": (
                    f"Declined {ev_type} of {amount} Taka: available balance {acc.balance} is insufficient."
                ),
            }
            self.history.append(HistoryEntry(seq=seq, ts_sec=ts_sec, dt_dhaka=dt_dhaka, event=event))
            self.processed[seq] = StoredResult(
                payload_canon=payload_canon,
                status=200,
                body=body,
                event=event,
                decision="DECLINE",
                account_id=account_id,
                amount=amount,
            )
            return 200, body

        # Step 4: Rule engine
        ctx = FactContext(
            event=event,
            dt_dhaka=dt_dhaka,
            ts_sec=ts_sec,
            account_balance=acc.balance,
            confirmed_fraud_payees=self.confirmed_fraud_payees,
            history=self.history,
        )

        # Collect all built-in facts and features read by ANY enabled rule of the live ruleset
        ordered_facts: list[str] = []
        seen_facts: set[str] = set()
        for rule in self.ruleset.rules:
            refs = collect_referenced_facts(rule.when)
            for kw in refs:
                if kw not in seen_facts and (kw in BUILTIN_FACT_KEYWORDS or kw in FEATURE_KEYWORDS):
                    seen_facts.add(kw)
                    ordered_facts.append(kw)

        facts_out: dict[str, Any] = {}
        for kw in ordered_facts:
            val = ctx.get(kw)
            facts_out[kw] = None if val is MISSING else val

        matched_rules: list[str] = []
        matched_reasons: list[str] = []
        matched_decisions: list[str] = []
        should_freeze = False

        for rule in self.ruleset.rules:
            if eval_condition(rule.when, ctx.get):
                matched_rules.append(rule.id)
                matched_decisions.append(rule.decision)
                if rule.reason != "NONE" and rule.reason not in matched_reasons:
                    matched_reasons.append(rule.reason)
                if rule.decision == "DECLINE" and rule.freeze:
                    should_freeze = True
                if rule.stop:
                    break

        if not matched_rules:
            decision = self.ruleset.default_decision
            reason_codes = [self.ruleset.default_reason]
        else:
            if "DECLINE" in matched_decisions:
                decision = "DECLINE"
            elif "HOLD" in matched_decisions:
                decision = "HOLD"
            else:
                decision = "APPROVE"
            reason_codes = matched_reasons if matched_reasons else ["NONE"]

        # Step 5: Hold capacity (per Dhaka clock hour)
        capacity_exceeded = False
        if decision == "HOLD":
            hour_key = dt_dhaka.strftime("%Y-%m-%dT%H")
            used = self.holds_by_hour.get(hour_key, 0)
            if used >= self.hold_capacity_per_hour:
                decision = "APPROVE"
                reason_codes = ["HOLD_CAPACITY_EXCEEDED"]
                capacity_exceeded = True
            else:
                self.holds_by_hour[hour_key] = used + 1

        # Step 6: Freeze
        actions: list[dict[str, str]] = []
        if decision == "DECLINE" and should_freeze:
            actions = [{"type": "FREEZE", "account_id": account_id}]
            acc.frozen = True

        # Step 7: Apply balance / hold effects and store
        is_internal = ev_type == "TRANSFER" and event.get("rail") == "INTERNAL"
        receiver_id = event["counterparty"]["account_id"] if is_internal else None

        if decision == "APPROVE":
            acc.balance -= amount
            if is_internal and receiver_id is not None:
                self.accounts[receiver_id].balance += amount
        elif decision == "HOLD":
            acc.balance -= amount

        explanation = self._build_explanation(
            decision=decision,
            matched_rules=matched_rules,
            reason_codes=reason_codes,
            actions=actions,
            facts_out=facts_out,
            capacity_exceeded=capacity_exceeded,
        )

        body = {
            "decision": decision,
            "reason_codes": reason_codes,
            "matched_rules": matched_rules,
            "actions": actions,
            "balance_after": acc.balance,
            "facts": facts_out,
            "explanation": explanation,
        }

        self.history.append(HistoryEntry(seq=seq, ts_sec=ts_sec, dt_dhaka=dt_dhaka, event=event))
        self.processed[seq] = StoredResult(
            payload_canon=payload_canon,
            status=200,
            body=body,
            event=event,
            decision=decision,
            hold_open=(decision == "HOLD"),
            account_id=account_id,
            amount=amount,
            is_internal=is_internal,
            receiver_account_id=receiver_id,
        )
        return 200, body

    def _apply_analyst_verdict(self, ref_seq: int, verdict: str) -> None:
        rec = self.processed.get(ref_seq)
        if rec is None:
            return

        # §10.4: A FRAUD verdict on a TRANSFER marks payee confirmed_fraud regardless of our decision
        if verdict == "FRAUD" and rec.event.get("type") == "TRANSFER":
            cp_id = rec.event["counterparty"]["account_id"]
            self.confirmed_fraud_payees.add(cp_id)

        # Money effect only if our stored decision was HOLD and the hold is still open
        if rec.decision == "HOLD" and rec.hold_open and rec.account_id is not None:
            rec.hold_open = False
            if verdict == "FRAUD":
                self.accounts[rec.account_id].balance += rec.amount
            elif verdict == "LEGIT":
                if rec.is_internal and rec.receiver_account_id is not None:
                    self.accounts[rec.receiver_account_id].balance += rec.amount

    @staticmethod
    def _build_explanation(
        decision: str,
        matched_rules: list[str],
        reason_codes: list[str],
        actions: list[dict[str, str]],
        facts_out: dict[str, Any],
        capacity_exceeded: bool,
    ) -> str:
        rules_str = ", ".join(matched_rules) if matched_rules else "default"
        reasons_str = ", ".join(reason_codes)
        facts_parts = []
        for k, v in facts_out.items():
            if isinstance(v, bool):
                v_str = "true" if v else "false"
            elif v is None:
                v_str = "null"
            else:
                v_str = str(v)
            facts_parts.append(f"{k}={v_str}")
        facts_str = ", ".join(facts_parts) if facts_parts else "none"
        extra = " (hold capacity exceeded)" if capacity_exceeded else ""
        freeze_str = " [FREEZE]" if actions else ""
        return f"{decision} by {rules_str} ({reasons_str}){extra}{freeze_str}; facts: {facts_str}."


class NightWatchEngine:
    """Thread-safe coordinator managing isolated sessions."""

    def __init__(self) -> None:
        self._sessions_lock = threading.Lock()
        self._sessions: dict[str, SessionState] = {}

    def decide_raw(self, raw_body: bytes) -> tuple[int, dict[str, Any]]:
        try:
            text = raw_body.decode("utf-8")
            payload = json.loads(text)
        except Exception:
            return 400, {"error": "MALFORMED_JSON"}

        return self.decide(payload)

    def decide(self, payload: Any) -> tuple[int, dict[str, Any]]:
        try:
            ev_type = validate_event_envelope_and_fields(payload)
        except ValidationError as exc:
            return exc.status, {"error": exc.code}

        session_id: str = payload["session_id"]
        payload_canon = canonical_payload(payload)

        if ev_type == "SESSION_START":
            return self._handle_session_start(session_id, payload, payload_canon)

        with self._sessions_lock:
            session = self._sessions.get(session_id)

        if session is None:
            return 400, {"error": "UNKNOWN_SESSION"}

        if ev_type in MONEY_TYPES:
            if payload["account_id"] not in session.accounts:
                return 400, {"error": "UNKNOWN_ACCOUNT"}
            if ev_type == "TRANSFER" and payload["rail"] == "INTERNAL":
                if payload["counterparty"]["account_id"] not in session.accounts:
                    return 400, {"error": "UNKNOWN_ACCOUNT"}

        return session.handle_event(payload, payload_canon)

    def _handle_session_start(
        self, session_id: str, payload: dict[str, Any], payload_canon: str
    ) -> tuple[int, dict[str, Any]]:
        with self._sessions_lock:
            existing = self._sessions.get(session_id)
            if existing is None:
                return self._create_session_locked(session_id, payload, payload_canon)
        return existing.handle_event(payload, payload_canon)

    def _create_session_locked(
        self, session_id: str, payload: dict[str, Any], payload_canon: str
    ) -> tuple[int, dict[str, Any]]:

            cfg = payload["config"]
            accounts: dict[str, AccountState] = {}
            for acc in cfg["accounts"]:
                accounts[acc["account_id"]] = AccountState(
                    account_id=acc["account_id"],
                    customer_id=acc["customer_id"],
                    balance=acc["balance"],
                )

            raw_rules = cfg["rules"]
            compile_failed = False
            try:
                ruleset = compile_ruleset(raw_rules)
            except CompilationError:
                compile_failed = True
                # Fallback: night exists with config, accounts, and default-only empty rules
                default_obj = raw_rules.get("default") if isinstance(raw_rules, dict) else {}
                if not isinstance(default_obj, dict):
                    default_obj = {}
                def_dec = default_obj.get("decision", "APPROVE")
                def_reason = default_obj.get("reason", "NONE")
                ruleset = CompiledRuleset(
                    version=str(raw_rules.get("version", "fallback")) if isinstance(raw_rules, dict) else "fallback",
                    default_decision=def_dec if def_dec in ("APPROVE", "HOLD", "DECLINE") else "APPROVE",
                    default_reason=def_reason if isinstance(def_reason, str) else "NONE",
                    rules=[],
                    all_rules=[],
                )

            session = SessionState(
                session_id=session_id,
                gap_timeout_ms=cfg["gap_timeout_ms"],
                hold_capacity_per_hour=cfg["hold_capacity_per_hour"],
                accounts=accounts,
                ruleset=ruleset,
            )

            dt_dhaka = parse_dhaka_ts(payload["ts"])
            ts_sec = int(dt_dhaka.timestamp())

            if compile_failed:
                status = 422
                body: dict[str, Any] = {"error": "COMPILATION_FAILED"}
                session.processed[1] = StoredResult(
                    payload_canon=payload_canon,
                    status=status,
                    body=body,
                    event=payload,
                )
            else:
                status = 200
                body = _ack_body()
                session.history.append(
                    HistoryEntry(seq=1, ts_sec=ts_sec, dt_dhaka=dt_dhaka, event=payload)
                )
                session.processed[1] = StoredResult(
                    payload_canon=payload_canon,
                    status=status,
                    body=body,
                    event=payload,
                    decision="ACK",
                )

            self._sessions[session_id] = session
            return status, body
