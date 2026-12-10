"""Comprehensive automated tests for Night Watch service."""

from __future__ import annotations

import concurrent.futures
import json
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from night_watch.compiler import CompilationError, compile_rule, compile_ruleset
from night_watch.engine import NightWatchEngine
from night_watch.evaluator import eval_leaf
from night_watch.keywords import FEATURE_KEYWORDS
from night_watch.server import NightWatchHTTPServer

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "Night_Watch_Night_0.json"


def _customer(
    cid: str = "C-1",
    segment: str = "SALARIED",
    age_band: str = "26-35",
    avg_monthly_out: int = 30000,
    home_geo: str = "Dhaka",
    account_age_days: int = 365,
    last_active_days: int = 1,
) -> dict[str, Any]:
    return {
        "id": cid,
        "segment": segment,
        "age_band": age_band,
        "account_age_days": account_age_days,
        "last_active_days": last_active_days,
        "avg_monthly_out": avg_monthly_out,
        "home_geo": home_geo,
    }


def _session_start(
    session_id: str,
    rules: list[dict[str, Any]],
    accounts: list[dict[str, Any]] | None = None,
    hold_capacity_per_hour: int = 5,
    gap_timeout_ms: int = 200,
    default_decision: str = "APPROVE",
    default_reason: str = "NONE",
) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": 1,
        "ts": "2026-12-10T22:30:00+06:00",
        "received_at": "2026-12-10T22:30:00+06:00",
        "type": "SESSION_START",
        "config": {
            "night_start": "2026-12-10T22:30:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": hold_capacity_per_hour,
            "gap_timeout_ms": gap_timeout_ms,
            "accounts": accounts
            or [
                {"account_id": "A-1", "customer_id": "C-1", "balance": 100000},
                {"account_id": "A-2", "customer_id": "C-2", "balance": 50000},
            ],
            "rules": {
                "version": "R-1",
                "default": {"decision": default_decision, "reason": default_reason},
                "rules": rules,
            },
        },
    }


def _http_json(url: str, method: str = "GET", payload: Any = None, raw: bytes | None = None) -> tuple[int, dict[str, Any]]:
    data: bytes | None = raw
    headers: dict[str, str] = {}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    elif raw is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"

    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode("utf-8"))


class TestNight0Replay(unittest.TestCase):
    def setUp(self) -> None:
        self.server = NightWatchHTTPServer(("127.0.0.1", 0), NightWatchEngine())
        self.port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def test_health_and_night_0_full_replay(self) -> None:
        status, body = _http_json(f"{self.base_url}/health")
        self.assertEqual(status, 200)
        self.assertEqual(body, {"status": "ok"})

        night0 = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
        deliveries = night0["deliveries"]

        # Replay deliveries in exact grader order, sending OOO wave [4, 3] concurrently (stagger 50ms)
        by_seq = {d["event"]["seq"]: d for d in deliveries}

        # seq 1, 2 sequential
        for seq in (1, 2):
            d = by_seq[seq]
            st, resp = _http_json(f"{self.base_url}/decide", "POST", d["event"])
            self.assertEqual(st, d["status"])
            self.assertEqual(resp, d["body"])

        # OOO wave: seq 4 sent first, seq 3 sent 50ms later
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            fut4 = pool.submit(_http_json, f"{self.base_url}/decide", "POST", by_seq[4]["event"])
            time.sleep(0.05)
            fut3 = pool.submit(_http_json, f"{self.base_url}/decide", "POST", by_seq[3]["event"])
            st3, resp3 = fut3.result(timeout=5)
            st4, resp4 = fut4.result(timeout=5)

        self.assertEqual(st3, by_seq[3]["status"])
        self.assertEqual(resp3, by_seq[3]["body"])
        self.assertEqual(st4, by_seq[4]["status"])
        self.assertEqual(resp4, by_seq[4]["body"])

        # seq 5, 6, 7 sequential
        resps: dict[int, dict[str, Any]] = {}
        for seq in (5, 6, 7):
            d = by_seq[seq]
            st, resp = _http_json(f"{self.base_url}/decide", "POST", d["event"])
            resps[seq] = resp
            self.assertEqual(st, d["status"])
            for key in ("decision", "reason_codes", "matched_rules", "actions", "balance_after", "facts"):
                if key in d["body"]:
                    self.assertEqual(resp[key], d["body"][key], f"Mismatch on seq {seq} field {key}")
            if "explanation" in d["body"]:
                self.assertIsInstance(resp.get("explanation"), str)
                self.assertTrue(len(resp["explanation"]) > 0)

        # Duplicate of seq 6 after session progressed must still return exact stored response
        st6_dup, resp6_dup = _http_json(f"{self.base_url}/decide", "POST", by_seq[6]["event"])
        self.assertEqual(st6_dup, 200)
        self.assertEqual(resp6_dup, resps[6])

        # Modified payload for seq 6 -> 409 PAYLOAD_MISMATCH
        mod6 = dict(by_seq[6]["event"])
        mod6["amount"] = 15001
        st6_mis, resp6_mis = _http_json(f"{self.base_url}/decide", "POST", mod6)
        self.assertEqual((st6_mis, resp6_mis), (409, {"error": "PAYLOAD_MISMATCH"}))


class TestCompilerAndEvaluator(unittest.TestCase):
    def test_night_0_rule_asts_exact(self) -> None:
        night0 = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
        r1 = night0["deliveries"][0]["event"]["config"]["rules"]["rules"][0]
        cr1 = compile_rule(r1)
        self.assertEqual(cr1.decision, "DECLINE")
        self.assertEqual(cr1.reason, "ACCOUNT_TAKEOVER")
        self.assertTrue(cr1.freeze)
        self.assertTrue(cr1.stop)
        self.assertEqual(
            cr1.when,
            {
                "all": [
                    {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
                    {"fact": "counterparty.is_new", "op": "eq", "value": True},
                    {
                        "any": [
                            {"fact": "event.amount", "op": "gte", "value": 50000},
                            {"fact": "f.out_count_10m", "op": "gte", "value": 1},
                        ]
                    },
                ]
            },
        )

        r2_list = night0["deliveries"][4]["event"]["rules"]["rules"]
        cr2 = compile_rule(r2_list[0])
        self.assertEqual(cr2.when, cr1.when)
        cr3 = compile_rule(r2_list[1])
        self.assertEqual(cr3.decision, "HOLD")
        self.assertEqual(cr3.reason, "ACCOUNT_TAKEOVER")
        self.assertFalse(cr3.freeze)
        self.assertFalse(cr3.stop)
        self.assertEqual(
            cr3.when,
            {
                "all": [
                    {"fact": "f.failed_logins_45m", "op": "gte", "value": 2},
                    {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
                ]
            },
        )

    def test_complex_grouping_not_lists_types_and_unknown_fact(self) -> None:
        rule = compile_rule(
            {
                "id": "R-COMPLEX",
                "priority": 1,
                "enabled": True,
                "text": (
                    "If all of these: whether the payee is new equals the number 1, "
                    "it is not the case that either the merchant's country is none of these: \"BD\" or the memo contains any of these, ignoring case: \"Cash\", \"ইনভেস্ট\", "
                    "and the customer's risk score is more than 80, "
                    "then hold it for the analysts as card testing, and keep checking the rest."
                ),
            }
        )
        self.assertEqual(rule.decision, "HOLD")
        self.assertEqual(rule.reason, "CARD_TESTING")
        self.assertFalse(rule.stop)
        children = rule.when["all"]
        self.assertEqual(children[0], {"fact": "counterparty.is_new", "op": "eq", "value": 1})
        self.assertIn("not", children[1])
        self.assertEqual(
            children[1]["not"],
            {
                "any": [
                    {"fact": "event.merchant.country", "op": "not_in", "value": ["BD"]},
                    {"fact": "event.memo", "op": "contains_any", "value": ["Cash", "ইনভেস্ট"]},
                ]
            },
        )
        self.assertTrue(children[2]["fact"].startswith("unknown."))
        self.assertEqual(children[2]["op"], "gt")
        self.assertEqual(children[2]["value"], 80)

    def test_empty_lists_and_empty_groups(self) -> None:
        r = compile_rule(
            {
                "id": "R-EMPTY",
                "priority": 5,
                "enabled": True,
                "text": (
                    "If both all of an empty list of conditions are met, which is always true "
                    "and the memo is one of an empty list of values, which is never true, "
                    "then approve it with no fraud reason, and don't check any further rules."
                ),
            }
        )
        self.assertEqual(
            r.when,
            {
                "all": [
                    {"all": []},
                    {"fact": "event.memo", "op": "in", "value": []},
                ]
            },
        )

    def test_evaluator_strict_types_missing_and_nfc(self) -> None:
        # Boolean vs integer strictness
        self.assertFalse(eval_leaf(True, "eq", 1))
        self.assertFalse(eval_leaf(True, "neq", 1))
        self.assertFalse(eval_leaf(True, "gt", 0))
        self.assertFalse(eval_leaf(True, "in", [1]))
        self.assertTrue(eval_leaf(True, "not_in", [1]))

        # Missing / null semantics
        from night_watch.evaluator import MISSING

        for op in ("eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any"):
            self.assertFalse(eval_leaf(MISSING, op, "x" if op == "eq" else []))
            self.assertFalse(eval_leaf(None, op, 10 if op in ("gt", "gte", "lt", "lte") else []))
        self.assertTrue(eval_leaf(MISSING, "is_missing", None))
        self.assertTrue(eval_leaf(None, "is_missing", None))
        self.assertFalse(eval_leaf("", "is_missing", None))

        # Unicode NFC + case folding in contains_any
        decomposed = "Cafe\u0301 CASH"
        self.assertTrue(eval_leaf(decomposed, "contains_any", ["caf\u00e9"]))
        self.assertTrue(eval_leaf("", "contains_any", [""]))
        self.assertFalse(eval_leaf("hello", "contains_any", []))
        self.assertFalse(eval_leaf(123, "contains_any", ["123"]))

        # >32-bit integers
        big = 10_000_000_000_000
        self.assertTrue(eval_leaf(big, "gte", 9_999_999_999_999))

    def test_all_49_features_recognized_by_compiler(self) -> None:
        # Ensure every feature phrase maps cleanly to its exact §2 keyword
        samples = [
            ("the number of different MFS agents among earlier MFS cash-outs of the same account in the 90 minutes before this event is 2 or more", "f.agents_90m"),
            ("the number of earlier bill payments of the same account in the 20 minutes before this event is 2 or more", "f.bills_20m"),
            ("the number of earlier card payments of the same card in the 30 minutes before this event is 2 or more", "f.card_30m"),
            ("the number of earlier card payments of the same card in the 5 minutes before this event is 2 or more", "f.card_cnt_5m"),
            ("the number of earlier card payments of the same card in the 10 minutes before this event is 2 or more", "f.card_count_10m"),
            ("the largest amount among earlier card payments of the same card in the 120 minutes before this event is 5000 or more", "f.card_max_120m"),
            ("the largest amount among earlier card payments of the same card in the 30 minutes before this event is 5000 or more", "f.card_max_30m"),
            ("the number of earlier card payments of the same card in the 15 minutes before this event is 2 or more", "f.card_txn_15m"),
            ("the number of earlier MFS cash-outs of the same customer in the 60 minutes before this event is 2 or more", "f.cash_count_60m"),
            ("the largest amount among earlier MFS cash-outs of the same account in the 45 minutes before this event is 5000 or more", "f.cash_max_45m"),
            ("the number of earlier MFS cash-outs of the same account in the 10 minutes before this event is 2 or more", "f.cashouts_10m"),
            ("the number of different sender accounts among earlier transfers of the same payee in the 30 minutes before this event is 2 or more", "f.cp_senders_30m"),
            ("the sum of amount over earlier transfers or logins of the same customer in the 60 minutes before this event is 5000 or more", "f.cust_amt_60m"),
            ("the number of earlier transfers or MFS cash-outs of the same device whose amount is at least 10000 in the 60 minutes before this event is 2 or more", "f.dev_big_60m"),
            ("the number of earlier failed logins of the same device in the 30 minutes before this event is 2 or more", "f.dev_fail_30m"),
            ("the number of different customers among earlier logins or transfers of the same device in the 60 minutes before this event is 2 or more", "f.dev_people_60m"),
            ("the number of different devices among earlier logins of the same customer in the 60 minutes before this event is 2 or more", "f.devices_60m"),
            ("the number of failed logins of the same customer in the 25 minutes before this event is 2 or more", "f.failed_25m"),
            ("the number of failed logins of the same customer in the 20 minutes before this event is 2 or more", "f.failed_logins_20m"),
            ("the number of failed logins of the same customer in the 30 minutes before this event is 2 or more", "f.failed_logins_30m"),
            ("the number of failed logins of the same customer in the 45 minutes before this event is 2 or more", "f.failed_logins_45m"),
            ("the number of failed logins of the same customer in the 60 minutes before this event is 2 or more", "f.failed_logins_60m"),
            ("the memo of the latest earlier transfer of the same account contains any of these, ignoring case: \"gift\"", "f.last_memo"),
            ("the memo of the latest earlier transfer or MFS cash-out of the same account contains any of these, ignoring case: \"gift\"", "f.last_out_memo"),
            ("the method of the latest earlier password reset of the same customer equals \"CALL_CENTER\"", "f.last_reset_method"),
            ("the minutes since the latest earlier device change of the same customer is 60 or less", "f.mins_since_device_change"),
            ("the minutes since the latest earlier failed login of the same customer is 60 or less", "f.mins_since_fail"),
            ("the minutes since the latest earlier successful login of the same customer is 60 or less", "f.mins_since_login"),
            ("the minutes since the latest earlier outgoing payment (transfer, MFS cash-out, card payment or bill payment) of the same account is 60 or less", "f.mins_since_out"),
            ("the minutes since the latest earlier password reset of the same customer is 60 or less", "f.mins_since_reset"),
            ("the minutes since the latest earlier SIM swap of the same customer is 60 or less", "f.mins_since_sim_swap"),
            ("the new device of the latest earlier device change of the same customer equals \"D-9\"", "f.new_device"),
            ("the number of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) of the same account in the 60 minutes before this event is 2 or more", "f.out_cnt_60m"),
            ("the number of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) of the same account in the 10 minutes before this event is 2 or more", "f.out_count_10m"),
            ("the number of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) of the same account in the 15 minutes before this event is 2 or more", "f.out_count_15m"),
            ("the number of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) of the same account in the 20 minutes before this event is 2 or more", "f.out_count_20m"),
            ("the number of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) of the same account in the 25 minutes before this event is 2 or more", "f.out_count_25m"),
            ("the number of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) of the same account in the 30 minutes before this event is 2 or more", "f.out_count_30m"),
            ("the sum of amount over earlier transfers to a new payee of the same account in the 90 minutes before this event is 10000 or more", "f.out_new_sum_90m"),
            ("the total amount of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) of the same account in the 30 minutes before this event (the current event also counts) is 10000 or more", "f.out_sum_30m_inc"),
            ("the total amount of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) of the same account in the 15 minutes before this event is 10000 or more", "f.out_sum_15m"),
            ("the total amount of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) of the same account in the 30 minutes before this event is 10000 or more", "f.out_sum_30m"),
            ("the total amount of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) of the same account in the 60 minutes before this event is 10000 or more", "f.out_sum_60m"),
            ("the total amount of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) of the same account in the 90 minutes before this event is 10000 or more", "f.out_sum_90m"),
            ("the number of different sender accounts among earlier transfers to the same payee in the 60 minutes before this event is 2 or more", "f.payers_60m"),
            ("the number of different sender accounts among earlier transfers to the same payee in the 15 minutes before this event is 2 or more", "f.senders_15m"),
            ("the number of different sender accounts among earlier transfers to the same payee in the 60 minutes before this event (the current event also counts) is 2 or more", "f.senders_to_cp_60m"),
            ("the number of earlier card payments of the same card whose amount is at most 100 in the 10 minutes before this event is 2 or more", "f.small_card_10m"),
            ("the largest amount among earlier transfers of the same account in the 60 minutes before this event is 10000 or more", "f.tr_max_60m"),
        ]
        seen = set()
        for cond, expected_kw in samples:
            r = compile_rule(
                {
                    "id": "R-T",
                    "priority": 1,
                    "enabled": True,
                    "text": f"If {cond}, then hold it for the analysts as account takeover, and keep checking the rest.",
                }
            )
            self.assertEqual(r.when["fact"], expected_kw, f"Failed for phrase: {cond}")
            seen.add(expected_kw)
        self.assertEqual(seen, FEATURE_KEYWORDS)


class TestEngineMechanicsAndEdgeCases(unittest.TestCase):
    def test_validation_400_and_422_semantics(self) -> None:
        eng = NightWatchEngine()

        # 400 MALFORMED_JSON
        st, body = eng.decide_raw(b"{not json")
        self.assertEqual((st, body), (400, {"error": "MALFORMED_JSON"}))
        st, body = eng.decide_raw(b"[1, 2]")
        self.assertEqual((st, body), (400, {"error": "MALFORMED_JSON"}))

        # 400 UNKNOWN_SESSION
        st, body = eng.decide(
            {
                "session_id": "NOPE",
                "seq": 2,
                "ts": "2026-12-10T22:31:00+06:00",
                "received_at": "2026-12-10T22:31:00+06:00",
                "type": "SIM_SWAP",
                "customer": _customer(),
            }
        )
        self.assertEqual((st, body), (400, {"error": "UNKNOWN_SESSION"}))

        # 422 COMPILATION_FAILED on SESSION_START: session still exists with default-only fallback
        bad_start = _session_start(
            "S-422",
            rules=[{"id": "R-BAD", "priority": 1, "enabled": True, "text": "Gibberish without outcome"}],
            default_decision="HOLD",
            default_reason="MULE_ACTIVITY",
        )
        st, body = eng.decide(bad_start)
        self.assertEqual((st, body), (422, {"error": "COMPILATION_FAILED"}))
        # Duplicate of 422 SESSION_START returns 422
        st, body = eng.decide(bad_start)
        self.assertEqual((st, body), (422, {"error": "COMPILATION_FAILED"}))
        # Different payload at seq=1 -> 409 PAYLOAD_MISMATCH
        bad_start2 = _session_start("S-422", rules=[])
        st, body = eng.decide(bad_start2)
        self.assertEqual((st, body), (409, {"error": "PAYLOAD_MISMATCH"}))

        # Next valid money-out at seq=2 uses default HOLD from fallback
        st, body = eng.decide(
            {
                "session_id": "S-422",
                "seq": 2,
                "ts": "2026-12-10T22:31:00+06:00",
                "received_at": "2026-12-10T22:31:00+06:00",
                "type": "BILL_PAY",
                "customer": _customer(),
                "account_id": "A-1",
                "amount": 1000,
                "biller_category": "ELECTRICITY",
            }
        )
        self.assertEqual(st, 200)
        self.assertEqual(body["decision"], "HOLD")
        self.assertEqual(body["reason_codes"], ["MULE_ACTIVITY"])
        self.assertEqual(body["balance_after"], 99000)

        # Now start a clean session to test 400 non-mutation & 422 RULES_UPDATE fallback
        eng.decide(
            _session_start(
                "S-VAL",
                rules=[
                    {
                        "id": "R-1",
                        "priority": 10,
                        "enabled": True,
                        "text": "If the amount is 5000 or more, then hold it as card testing, and keep checking the rest.",
                    }
                ],
            )
        )

        # 400 MISSING_FIELD (missing counterparty.first_seen key) does NOT consume seq 2
        st, body = eng.decide(
            {
                "session_id": "S-VAL",
                "seq": 2,
                "ts": "2026-12-10T22:31:00+06:00",
                "received_at": "2026-12-10T22:31:00+06:00",
                "type": "TRANSFER",
                "customer": _customer(),
                "account_id": "A-1",
                "amount": 1000,
                "rail": "NPSB",
                "device_id": "D-1",
                "geo": "Dhaka",
                "counterparty": {"account_id": "X-1", "bank": "B", "name": "N"},
            }
        )
        self.assertEqual((st, body), (400, {"error": "MISSING_FIELD"}))

        # 400 INVALID_FIELD (bool amount)
        st, body = eng.decide(
            {
                "session_id": "S-VAL",
                "seq": 2,
                "ts": "2026-12-10T22:31:00+06:00",
                "received_at": "2026-12-10T22:31:00+06:00",
                "type": "BILL_PAY",
                "customer": _customer(),
                "account_id": "A-1",
                "amount": True,
                "biller_category": "GAS",
            }
        )
        self.assertEqual((st, body), (400, {"error": "INVALID_FIELD"}))

        # 400 UNKNOWN_TYPE
        st, body = eng.decide(
            {
                "session_id": "S-VAL",
                "seq": 2,
                "ts": "2026-12-10T22:31:00+06:00",
                "received_at": "2026-12-10T22:31:00+06:00",
                "type": "WIRE_TRANSFER",
            }
        )
        self.assertEqual((st, body), (400, {"error": "UNKNOWN_TYPE"}))

        # 400 UNKNOWN_ACCOUNT (INTERNAL transfer target not in config.accounts)
        st, body = eng.decide(
            {
                "session_id": "S-VAL",
                "seq": 2,
                "ts": "2026-12-10T22:31:00+06:00",
                "received_at": "2026-12-10T22:31:00+06:00",
                "type": "TRANSFER",
                "customer": _customer(),
                "account_id": "A-1",
                "amount": 1000,
                "rail": "INTERNAL",
                "device_id": "D-1",
                "geo": "Dhaka",
                "counterparty": {"account_id": "A-999", "bank": "Byte", "name": "X", "first_seen": None},
            }
        )
        self.assertEqual((st, body), (400, {"error": "UNKNOWN_ACCOUNT"}))

        # 422 RULES_UPDATE at seq=2 consumes seq 2 and keeps R-1
        bad_upd = {
            "session_id": "S-VAL",
            "seq": 2,
            "ts": "2026-12-10T22:32:00+06:00",
            "received_at": "2026-12-10T22:32:00+06:00",
            "type": "RULES_UPDATE",
            "rules": {"version": "R-2", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": [{"id": "X", "priority": 1, "enabled": True, "text": "invalid text"}]},
        }
        st, body = eng.decide(bad_upd)
        self.assertEqual((st, body), (422, {"error": "COMPILATION_FAILED"}))

        # seq=3 still uses R-1, and absent memo + extra unknown field are valid!
        st, body = eng.decide(
            {
                "session_id": "S-VAL",
                "seq": 3,
                "ts": "2026-12-10T22:33:00+06:00",
                "received_at": "2026-12-10T22:33:00+06:00",
                "type": "MFS_CASHOUT",
                "customer": _customer(),
                "account_id": "A-1",
                "amount": 5000,
                "agent_id": "AG-1",
                "geo": "Dhaka",
                "extra_ignored_field": {"hello": "world"},
            }
        )
        self.assertEqual(st, 200)
        self.assertEqual(body["decision"], "HOLD")
        self.assertEqual(body["matched_rules"], ["R-1"])

    def test_freeze_money_in_hold_capacity_and_analyst_verdicts(self) -> None:
        eng = NightWatchEngine()
        rules = [
            {
                "id": "R-DISABLED",
                "priority": 1,
                "enabled": False,
                "text": "If the hour is 22 or more, then decline it as card testing, and don't check any further rules.",
            },
            {
                "id": "R-CF",
                "priority": 5,
                "enabled": True,
                "text": "If the analysts have confirmed this payee as a fraudster, then decline it as an account takeover, freeze the account, and don't check any further rules.",
            },
            {
                "id": "R-HOLD",
                "priority": 10,
                "enabled": True,
                "text": "If the amount is 10000 or more, then hold it for the analysts as mule activity, and keep checking the rest.",
            },
        ]
        eng.decide(_session_start("S-BANK", rules=rules, hold_capacity_per_hour=1))

        # seq 2: INTERNAL transfer 10000 from A-1 to A-2 -> HOLD (uses 1/1 capacity in hour 22)
        st, b2 = eng.decide(
            {
                "session_id": "S-BANK",
                "seq": 2,
                "ts": "2026-12-10T22:35:00+06:00",
                "received_at": "2026-12-10T22:35:00+06:00",
                "type": "TRANSFER",
                "customer": _customer(),
                "account_id": "A-1",
                "amount": 10000,
                "rail": "INTERNAL",
                "device_id": "D-1",
                "geo": "Dhaka",
                "counterparty": {"account_id": "A-2", "bank": "Byte City", "name": "User 2", "first_seen": None},
                "memo": None,
            }
        )
        self.assertEqual(b2["decision"], "HOLD")
        self.assertEqual(b2["balance_after"], 90000)
        # Disabled rule's txn.hour must NOT be in facts!
        self.assertNotIn("txn.hour", b2["facts"])
        self.assertEqual(b2["facts"], {"counterparty.confirmed_fraud": False})

        # seq 3: Second HOLD in same hour 22 -> capacity exceeded -> APPROVE with HOLD_CAPACITY_EXCEEDED
        st, b3 = eng.decide(
            {
                "session_id": "S-BANK",
                "seq": 3,
                "ts": "2026-12-10T22:45:00+06:00",
                "received_at": "2026-12-10T23:05:00+06:00",  # received_at in hour 23, ts in hour 22!
                "type": "TRANSFER",
                "customer": _customer(),
                "account_id": "A-1",
                "amount": 10000,
                "rail": "INTERNAL",
                "device_id": "D-1",
                "geo": "Dhaka",
                "counterparty": {"account_id": "A-2", "bank": "Byte City", "name": "User 2", "first_seen": None},
            }
        )
        self.assertEqual(b3["decision"], "APPROVE")
        self.assertEqual(b3["reason_codes"], ["HOLD_CAPACITY_EXCEEDED"])
        self.assertEqual(b3["matched_rules"], ["R-HOLD"])
        self.assertEqual(b3["balance_after"], 80000)  # A-1 debited, A-2 now has 60000!

        # seq 4: ANALYST_VERDICT LEGIT on seq 2 -> credits A-2 (+10000 -> 70000), capacity in hour 22 still 1/1
        eng.decide(
            {
                "session_id": "S-BANK",
                "seq": 4,
                "ts": "2026-12-10T22:46:00+06:00",
                "received_at": "2026-12-10T22:46:00+06:00",
                "type": "ANALYST_VERDICT",
                "ref_seq": 2,
                "verdict": "LEGIT",
            }
        )

        # Check A-2 balance via a small BILL_PAY on A-2 in hour 23 (ts 23:01) -> should be 70000 - 10000 = 60000, HOLD (new hour 23!)
        st, b5 = eng.decide(
            {
                "session_id": "S-BANK",
                "seq": 5,
                "ts": "2026-12-10T23:01:00+06:00",
                "received_at": "2026-12-10T23:01:00+06:00",
                "type": "TRANSFER",
                "customer": _customer("C-2"),
                "account_id": "A-2",
                "amount": 10000,
                "rail": "NPSB",
                "device_id": "D-2",
                "geo": "Dhaka",
                "counterparty": {"account_id": "X-FRAUD", "bank": "Other", "name": "Bad", "first_seen": None},
            }
        )
        self.assertEqual(b5["decision"], "HOLD")
        self.assertEqual(b5["balance_after"], 60000)

        # seq 6: ANALYST_VERDICT FRAUD on seq 5 -> releases 10000 to A-2 (back to 70000), marks X-FRAUD confirmed_fraud
        eng.decide(
            {
                "session_id": "S-BANK",
                "seq": 6,
                "ts": "2026-12-10T23:02:00+06:00",
                "received_at": "2026-12-10T23:02:00+06:00",
                "type": "ANALYST_VERDICT",
                "ref_seq": 5,
                "verdict": "FRAUD",
            }
        )

        # seq 7: Transfer from A-1 to X-FRAUD -> R-CF matches -> DECLINE + FREEZE!
        st, b7 = eng.decide(
            {
                "session_id": "S-BANK",
                "seq": 7,
                "ts": "2026-12-10T23:03:00+06:00",
                "received_at": "2026-12-10T23:03:00+06:00",
                "type": "TRANSFER",
                "customer": _customer(),
                "account_id": "A-1",
                "amount": 1000,
                "rail": "NPSB",
                "device_id": "D-1",
                "geo": "Dhaka",
                "counterparty": {"account_id": "X-FRAUD", "bank": "Other", "name": "Bad", "first_seen": None},
            }
        )
        self.assertEqual(b7["decision"], "DECLINE")
        self.assertEqual(b7["reason_codes"], ["ACCOUNT_TAKEOVER"])
        self.assertEqual(b7["actions"], [{"type": "FREEZE", "account_id": "A-1"}])
        self.assertEqual(b7["balance_after"], 80000)
        self.assertEqual(b7["facts"], {"counterparty.confirmed_fraud": True})

        # seq 8: Subsequent money-out on frozen A-1 -> Step 2 DECLINE ACCOUNT_FROZEN
        st, b8 = eng.decide(
            {
                "session_id": "S-BANK",
                "seq": 8,
                "ts": "2026-12-10T23:04:00+06:00",
                "received_at": "2026-12-10T23:04:00+06:00",
                "type": "BILL_PAY",
                "customer": _customer(),
                "account_id": "A-1",
                "amount": 500,
                "biller_category": "WATER",
            }
        )
        self.assertEqual(b8["decision"], "DECLINE")
        self.assertEqual(b8["reason_codes"], ["ACCOUNT_FROZEN"])
        self.assertEqual(b8["matched_rules"], [])
        self.assertEqual(b8["actions"], [])

        # seq 9: Money-in on frozen A-1 STILL credits immediately!
        st, b9 = eng.decide(
            {
                "session_id": "S-BANK",
                "seq": 9,
                "ts": "2026-12-10T23:05:00+06:00",
                "received_at": "2026-12-10T23:05:00+06:00",
                "type": "SALARY_CREDIT",
                "customer": _customer(),
                "account_id": "A-1",
                "amount": 25000,
                "source": "Employer Ltd",
            }
        )
        self.assertEqual(b9["decision"], "APPROVE")
        self.assertEqual(b9["reason_codes"], ["NONE"])
        self.assertEqual(b9["balance_after"], 105000)

        # seq 10: Check A-2 balance was indeed restored to 70000 and insufficient funds works
        st, b10 = eng.decide(
            {
                "session_id": "S-BANK",
                "seq": 10,
                "ts": "2026-12-10T23:06:00+06:00",
                "received_at": "2026-12-10T23:06:00+06:00",
                "type": "BILL_PAY",
                "customer": _customer("C-2"),
                "account_id": "A-2",
                "amount": 70001,
                "biller_category": "GAS",
            }
        )
        self.assertEqual(b10["decision"], "DECLINE")
        self.assertEqual(b10["reason_codes"], ["INSUFFICIENT_FUNDS"])
        self.assertEqual(b10["balance_after"], 70000)

    def test_gap_timeout_stale_seq_and_concurrent_bursts(self) -> None:
        server = NightWatchHTTPServer(("127.0.0.1", 0), NightWatchEngine())
        base_url = f"http://127.0.0.1:{server.server_address[1]}"
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            # Start session S-GAP with 150ms gap timeout
            st, _ = _http_json(f"{base_url}/decide", "POST", _session_start("S-GAP", rules=[], gap_timeout_ms=150))
            self.assertEqual(st, 200)

            # Skip seq 2; send seq 3 directly -> waits ~150ms, skips seq 2, returns 200
            ev3 = {
                "session_id": "S-GAP",
                "seq": 3,
                "ts": "2026-12-10T22:32:00+06:00",
                "received_at": "2026-12-10T22:32:00+06:00",
                "type": "SIM_SWAP",
                "customer": _customer(),
            }
            st, body = _http_json(f"{base_url}/decide", "POST", ev3)
            self.assertEqual(st, 200)
            self.assertEqual(body["decision"], "ACK")

            # Late arrival of dropped seq 2 -> 409 STALE_SEQ
            ev2_late = {
                "session_id": "S-GAP",
                "seq": 2,
                "ts": "2026-12-10T22:31:00+06:00",
                "received_at": "2026-12-10T22:35:00+06:00",
                "type": "SIM_SWAP",
                "customer": _customer(),
            }
            st, body = _http_json(f"{base_url}/decide", "POST", ev2_late)
            self.assertEqual((st, body), (409, {"error": "STALE_SEQ"}))

            # Concurrent rush-hour burst: 3 parallel nights x 10 events = 30 concurrent requests!
            sessions = ["BURST-1", "BURST-2", "BURST-3"]
            for sid in sessions:
                st, _ = _http_json(
                    f"{base_url}/decide",
                    "POST",
                    _session_start(
                        sid,
                        rules=[],
                        accounts=[{"account_id": "A-1", "customer_id": "C-1", "balance": 50000}],
                        gap_timeout_ms=1500,
                    ),
                )
                self.assertEqual(st, 200)

            def send_bill(sid: str, seq: int) -> tuple[str, int, int, dict[str, Any]]:
                # Deliberately stagger seq 2..11 slightly out of order
                if seq % 2 == 0:
                    time.sleep(0.02)
                ev = {
                    "session_id": sid,
                    "seq": seq,
                    "ts": f"2026-12-10T22:{30 + seq:02d}:00+06:00",
                    "received_at": f"2026-12-10T22:{30 + seq:02d}:05+06:00",
                    "type": "BILL_PAY",
                    "customer": _customer(),
                    "account_id": "A-1",
                    "amount": 10000,
                    "biller_category": "ELECTRICITY",
                }
                s, b = _http_json(f"{base_url}/decide", "POST", ev)
                return sid, seq, s, b

            with concurrent.futures.ThreadPoolExecutor(max_workers=30) as pool:
                futs = [pool.submit(send_bill, sid, seq) for sid in sessions for seq in range(2, 12)]
                results = [f.result(timeout=7) for f in futs]

            for sid, seq, s, b in results:
                self.assertEqual(s, 200)
                if seq <= 6:
                    self.assertEqual(b["decision"], "APPROVE")
                    self.assertEqual(b["balance_after"], 50000 - (seq - 1) * 10000)
                else:
                    self.assertEqual(b["decision"], "DECLINE")
                    self.assertEqual(b["reason_codes"], ["INSUFFICIENT_FUNDS"])
                    self.assertEqual(b["balance_after"], 0)
        finally:
            server.shutdown()
            server.server_close()

    def test_window_boundaries_inclusive_features_and_missing_keys(self) -> None:
        eng = NightWatchEngine()
        rules = [
            {
                "id": "R-FEAT",
                "priority": 10,
                "enabled": True,
                "text": (
                    "If all of these: the number of earlier card payments of the same card in the 5 minutes before this event is 0 or more, "
                    "the total amount of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) of the same account in the 30 minutes before this event (the current event also counts) is 5000 or more, "
                    "and the memo of the latest earlier transfer of the same account is missing or null, "
                    "then hold it for the analysts as card testing, and keep checking the rest."
                ),
            }
        ]
        eng.decide(_session_start("S-FEAT", rules=rules))

        # seq 2: TRANSFER with NO memo at 22:35
        eng.decide(
            {
                "session_id": "S-FEAT",
                "seq": 2,
                "ts": "2026-12-10T22:35:00+06:00",
                "received_at": "2026-12-10T22:35:00+06:00",
                "type": "TRANSFER",
                "customer": _customer(),
                "account_id": "A-1",
                "amount": 2000,
                "rail": "NPSB",
                "device_id": "D-1",
                "geo": "Dhaka",
                "counterparty": {"account_id": "X-1", "bank": "B", "name": "N", "first_seen": "2026-12-08"},
            }
        )

        # seq 3: BILL_PAY 3000 at 22:40 -> no card_id (so f.card_cnt_5m is null!), f.out_sum_30m_inc = 2000+3000 = 5000, f.last_memo = null
        st, b3 = eng.decide(
            {
                "session_id": "S-FEAT",
                "seq": 3,
                "ts": "2026-12-10T22:40:00+06:00",
                "received_at": "2026-12-10T22:40:00+06:00",
                "type": "BILL_PAY",
                "customer": _customer(),
                "account_id": "A-1",
                "amount": 3000,
                "biller_category": "NET",
            }
        )
        self.assertEqual(st, 200)
        # f.card_cnt_5m is missing (null) -> >= 0 evaluates to False!
        self.assertEqual(b3["decision"], "APPROVE")
        self.assertEqual(
            b3["facts"],
            {
                "f.card_cnt_5m": None,
                "f.out_sum_30m_inc": 5000,
                "f.last_memo": None,
            },
        )

    def test_priority_ties_multi_match_and_non_hold_fraud_verdict(self) -> None:
        eng = NightWatchEngine()
        # Same priority 10 -> code-point order: "R-A" < "R-B" < "R-a"
        rules = [
            {
                "id": "R-a",
                "priority": 10,
                "enabled": True,
                "text": "If the amount is 100 or more, then decline it as social engineering scam, and don't check any further rules.",
            },
            {
                "id": "R-B",
                "priority": 10,
                "enabled": True,
                "text": "If the amount is 100 or more, then approve it with no fraud reason, and keep checking the rest.",
            },
            {
                "id": "R-A",
                "priority": 10,
                "enabled": True,
                "text": "If the amount is 100 or more, then hold it for the analysts as card testing, and keep checking the rest.",
            },
            {
                "id": "R-NEVER",
                "priority": 20,
                "enabled": True,
                "text": "If the hour is 0 or more, then hold it as account takeover, and keep checking the rest.",
            },
        ]
        eng.decide(_session_start("S-PRIO", rules=rules))

        # seq 2: matches R-A (HOLD, CARD_TESTING, continue), R-B (APPROVE, NONE, continue), R-a (DECLINE, SOCIAL_ENGINEERING_SCAM, stop)
        # R-NEVER is NOT reached because R-a stops, YET its fact txn.hour IS still in facts!
        st, b2 = eng.decide(
            {
                "session_id": "S-PRIO",
                "seq": 2,
                "ts": "2026-12-10T22:35:00+06:00",
                "received_at": "2026-12-10T22:35:00+06:00",
                "type": "TRANSFER",
                "customer": _customer(),
                "account_id": "A-1",
                "amount": 500,
                "rail": "NPSB",
                "device_id": "D-1",
                "geo": "Dhaka",
                "counterparty": {"account_id": "X-BAD", "bank": "B", "name": "N", "first_seen": None},
            }
        )
        self.assertEqual(st, 200)
        self.assertEqual(b2["decision"], "DECLINE")
        self.assertEqual(b2["matched_rules"], ["R-A", "R-B", "R-a"])
        self.assertEqual(b2["reason_codes"], ["CARD_TESTING", "SOCIAL_ENGINEERING_SCAM"])
        self.assertEqual(b2["actions"], [])
        self.assertEqual(b2["facts"], {"txn.hour": 22})

        # seq 3: ANALYST_VERDICT FRAUD on DECLINED TRANSFER at seq 2 -> still sets confirmed_fraud for X-BAD!
        eng.decide(
            {
                "session_id": "S-PRIO",
                "seq": 3,
                "ts": "2026-12-10T22:36:00+06:00",
                "received_at": "2026-12-10T22:36:00+06:00",
                "type": "ANALYST_VERDICT",
                "ref_seq": 2,
                "verdict": "FRAUD",
            }
        )

        # seq 4: RULES_UPDATE to inspect counterparty.confirmed_fraud
        eng.decide(
            {
                "session_id": "S-PRIO",
                "seq": 4,
                "ts": "2026-12-10T22:37:00+06:00",
                "received_at": "2026-12-10T22:37:00+06:00",
                "type": "RULES_UPDATE",
                "rules": {
                    "version": "R-2",
                    "default": {"decision": "APPROVE", "reason": "NONE"},
                    "rules": [
                        {
                            "id": "R-CF",
                            "priority": 1,
                            "enabled": True,
                            "text": "If the analysts have confirmed this payee as a fraudster, then decline it as account takeover, and don't check any further rules.",
                        }
                    ],
                },
            }
        )
        st, b5 = eng.decide(
            {
                "session_id": "S-PRIO",
                "seq": 5,
                "ts": "2026-12-10T22:38:00+06:00",
                "received_at": "2026-12-10T22:38:00+06:00",
                "type": "TRANSFER",
                "customer": _customer(),
                "account_id": "A-1",
                "amount": 100,
                "rail": "NPSB",
                "device_id": "D-1",
                "geo": "Dhaka",
                "counterparty": {"account_id": "X-BAD", "bank": "B", "name": "N", "first_seen": None},
            }
        )
        self.assertEqual(b5["decision"], "DECLINE")
        self.assertEqual(b5["facts"], {"counterparty.confirmed_fraud": True})

    def test_builtin_facts_and_history_edge_cases(self) -> None:
        eng = NightWatchEngine()
        rules = [
            {
                "id": "R-BUILTINS",
                "priority": 1,
                "enabled": True,
                "text": (
                    "If all of these: "
                    "the available balance is 1000 or more, "
                    "the hour in Dhaka is 22 or more, "
                    "whether the location is the customer's home city equals true, "
                    "the percentage of monthly outgoing is 10 or more, "
                    "how many days ago the customer first paid this payee is 2 or more, "
                    "the minutes since this customer last added this payee as a beneficiary is 5 or more, "
                    "the memo of the latest earlier transfer of the same account is missing or null, "
                    "the method of the latest earlier password reset of the same customer equals \"CALL_CENTER\", "
                    "and the new device of the latest earlier device change of the same customer equals \"D-NEW\", "
                    "then hold it for the analysts as dormant reactivation, and don't check any further rules."
                ),
            }
        ]
        eng.decide(_session_start("S-BI", rules=rules))

        # seq 2: BENEFICIARY_ADD at 22:31
        eng.decide(
            {
                "session_id": "S-BI",
                "seq": 2,
                "ts": "2026-12-10T22:31:00+06:00",
                "received_at": "2026-12-10T22:31:00+06:00",
                "type": "BENEFICIARY_ADD",
                "customer": _customer(),
                "beneficiary": {"account_id": "X-BEN", "bank": "Bank", "name": "Ben"},
            }
        )
        # seq 3: PASSWORD_RESET at 22:32
        eng.decide(
            {
                "session_id": "S-BI",
                "seq": 3,
                "ts": "2026-12-10T22:32:00+06:00",
                "received_at": "2026-12-10T22:32:00+06:00",
                "type": "PASSWORD_RESET",
                "customer": _customer(),
                "device_id": "D-1",
                "method": "CALL_CENTER",
            }
        )
        # seq 4: DEVICE_CHANGE at 22:33
        eng.decide(
            {
                "session_id": "S-BI",
                "seq": 4,
                "ts": "2026-12-10T22:33:00+06:00",
                "received_at": "2026-12-10T22:33:00+06:00",
                "type": "DEVICE_CHANGE",
                "customer": _customer(),
                "old_device_id": "D-1",
                "new_device_id": "D-NEW",
            }
        )
        # seq 5: Earlier TRANSFER WITH memo "old" at 22:34
        eng.decide(
            {
                "session_id": "S-BI",
                "seq": 5,
                "ts": "2026-12-10T22:34:00+06:00",
                "received_at": "2026-12-10T22:34:00+06:00",
                "type": "TRANSFER",
                "customer": _customer(),
                "account_id": "A-1",
                "amount": 100,
                "rail": "NPSB",
                "device_id": "D-NEW",
                "geo": "Dhaka",
                "counterparty": {"account_id": "X-OTHER", "bank": "Bank", "name": "Other", "first_seen": None},
                "memo": "old",
            }
        )
        # seq 6: Later TRANSFER WITHOUT memo at 22:35 -> f.last_memo on seq 7 MUST be null (does NOT skip back to seq 5!)
        eng.decide(
            {
                "session_id": "S-BI",
                "seq": 6,
                "ts": "2026-12-10T22:35:00+06:00",
                "received_at": "2026-12-10T22:35:00+06:00",
                "type": "TRANSFER",
                "customer": _customer(),
                "account_id": "A-1",
                "amount": 100,
                "rail": "NPSB",
                "device_id": "D-NEW",
                "geo": "Dhaka",
                "counterparty": {"account_id": "X-OTHER", "bank": "Bank", "name": "Other", "first_seen": None},
            }
        )
        # seq 7: TRANSFER to X-BEN at 22:36:59 (5 mins 59 secs since 22:31:00 -> floor = 5)
        st, b7 = eng.decide(
            {
                "session_id": "S-BI",
                "seq": 7,
                "ts": "2026-12-10T22:36:59+06:00",
                "received_at": "2026-12-10T22:36:59+06:00",
                "type": "TRANSFER",
                "customer": _customer(avg_monthly_out=0, home_geo="Dhaka"),
                "account_id": "A-1",
                "amount": 5000,
                "rail": "NPSB",
                "device_id": "D-NEW",
                "geo": "Dhaka",
                "counterparty": {"account_id": "X-BEN", "bank": "Bank", "name": "Ben", "first_seen": "2026-12-08"},
            }
        )
        self.assertEqual(st, 200)
        self.assertEqual(b7["decision"], "HOLD")
        self.assertEqual(b7["reason_codes"], ["DORMANT_REACTIVATION"])
        self.assertEqual(
            b7["facts"],
            {
                "account.balance": 99800,
                "txn.hour": 22,
                "txn.geo_is_home": True,
                "txn.amount_pct_of_monthly_avg": 500000,
                "counterparty.first_seen_days": 2,
                "counterparty.mins_since_beneficiary_add": 5,
                "f.last_memo": None,
                "f.last_reset_method": "CALL_CENTER",
                "f.new_device": "D-NEW",
            },
        )

    def test_concurrent_in_flight_duplicate_and_bool_mismatch(self) -> None:
        eng = NightWatchEngine()
        eng.decide(_session_start("S-INF", rules=[], gap_timeout_ms=500))

        ev3 = {
            "session_id": "S-INF",
            "seq": 3,
            "ts": "2026-12-10T22:32:00+06:00",
            "received_at": "2026-12-10T22:32:00+06:00",
            "type": "LOGIN",
            "customer": _customer(),
            "device_id": "D-1",
            "geo": "Dhaka",
            "success": False,
        }
        ev2 = {
            "session_id": "S-INF",
            "seq": 2,
            "ts": "2026-12-10T22:31:00+06:00",
            "received_at": "2026-12-10T22:31:00+06:00",
            "type": "SIM_SWAP",
            "customer": _customer(),
        }

        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            f3a = pool.submit(eng.decide, ev3)
            time.sleep(0.03)
            f3b = pool.submit(eng.decide, ev3)  # concurrent duplicate while seq 3 is waiting for seq 2
            time.sleep(0.03)
            f2 = pool.submit(eng.decide, ev2)
            r2 = f2.result(timeout=3)
            r3a = f3a.result(timeout=3)
            r3b = f3b.result(timeout=3)

        self.assertEqual(r2[0], 200)
        self.assertEqual(r3a, r3b)
        self.assertEqual(r3a[0], 200)

        # Bool vs int in payload mismatch check (extra field with 1 vs true)
        ev2_a = dict(ev2, extra=1)
        ev2_b = dict(ev2, extra=True)
        eng.decide(_session_start("S-BOOL", rules=[]))
        self.assertEqual(eng.decide(ev2_a | {"session_id": "S-BOOL"})[0], 200)
        self.assertEqual(eng.decide(ev2_b | {"session_id": "S-BOOL"}), (409, {"error": "PAYLOAD_MISMATCH"}))




class GapStackingTest(unittest.TestCase):
    """Several consecutive lost events must not stack their gap timeouts."""

    def test_consecutive_losses_wait_one_gap_only(self) -> None:
        eng = NightWatchEngine()
        sid = "GAP-1"
        status, _ = eng.decide(_session_start(sid, [], gap_timeout_ms=300))
        self.assertEqual(status, 200)

        def end_event(seq: int) -> dict[str, Any]:
            return {"session_id": sid, "seq": seq, "type": "SESSION_END",
                    "ts": f"2026-12-10T23:{seq:02d}:00+06:00",
                    "received_at": f"2026-12-10T23:{seq:02d}:00+06:00"}

        t0 = time.monotonic()
        status, _ = eng.decide(end_event(9))  # seqs 2..8 never arrive
        elapsed = time.monotonic() - t0
        self.assertEqual(status, 200)
        self.assertLess(elapsed, 0.9, f"gaps stacked: {elapsed:.2f}s")
        for late in (2, 5, 8):
            status, body = eng.decide(end_event(late))
            self.assertEqual((status, body), (409, {"error": "STALE_SEQ"}))


if __name__ == "__main__":
    unittest.main()
