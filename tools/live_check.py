"""Corner-case checks for a running Night Watch service.

Usage:  python tools/live_check.py https://your-service.onrender.com
        python tools/live_check.py http://localhost:8080

Every check uses its own fresh session id, so you can run it as often as you like.
"""
import copy, json, sys, threading, time, urllib.error, urllib.request

base = (sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8080").rstrip("/")
RUN = str(int(time.time()))
results = []


def post(body, raw=False):
    data = body if raw else json.dumps(body).encode()
    req = urllib.request.Request(base + "/decide", data, {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def check(name, cond, detail=""):
    results.append(cond)
    print(("PASS  " if cond else "FAIL  ") + name + ("" if cond else "   -> " + str(detail)))


CUST = {"id": "C-1", "segment": "SALARIED", "age_band": "26-35", "avg_monthly_out": 30000,
        "home_geo": "Dhaka", "account_age_days": 365, "last_active_days": 1}
HOLD_RULE = "If the amount is 10000 or more, then hold it for the analysts as mule activity, and keep checking the rest."
FREEZE_RULE = ("If the amount is 20000 or more, then decline it as an account takeover, "
               "freeze the account, and don't check any further rules.")
FRAUD_RULE = ("If the analysts have confirmed this payee as a fraudster, then decline it as an account takeover, "
              "freeze the account, and don't check any further rules.")


def ts(minute, hour=22):
    return f"2026-12-10T{hour:02d}:{minute:02d}:00+06:00"


def start(sid, rules=(), cap=5, gap=300, bal=100000):
    return {"session_id": sid, "seq": 1, "ts": ts(30), "received_at": ts(30), "type": "SESSION_START",
            "config": {"night_start": ts(30), "night_end": "2026-12-11T04:00:00+06:00",
                       "hold_capacity_per_hour": cap, "gap_timeout_ms": gap,
                       "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": bal},
                                    {"account_id": "A-2", "customer_id": "C-2", "balance": 50000}],
                       "rules": {"version": "R-1", "default": {"decision": "APPROVE", "reason": "NONE"},
                                 "rules": [{"id": f"R-{i}", "priority": 10 * (i + 1), "enabled": True, "text": t}
                                           for i, t in enumerate(rules)]}}}


def transfer(sid, seq, amount, minute, hour=22, rail="NPSB", cp="X-1", acct="A-1", cust=None):
    return {"session_id": sid, "seq": seq, "ts": ts(minute, hour), "received_at": ts(minute, hour),
            "type": "TRANSFER", "customer": cust or CUST, "account_id": acct, "amount": amount,
            "rail": rail, "device_id": "D-1", "geo": "Dhaka",
            "counterparty": {"account_id": cp, "bank": "Eastern Bank", "name": "Someone", "first_seen": None},
            "memo": "test"}


def verdict(sid, seq, ref, v, minute):
    return {"session_id": sid, "seq": seq, "ts": ts(minute), "received_at": ts(minute),
            "type": "ANALYST_VERDICT", "ref_seq": ref, "verdict": v}


def sid(tag):
    return f"CHK-{RUN}-{tag}"


print("target:", base)
try:
    with urllib.request.urlopen(base + "/health", timeout=90) as r:
        check("health", r.status == 200 and json.loads(r.read()) == {"status": "ok"})
except Exception as e:
    check("health", False, e)

# ---------------------------------------------------------------- 1. validation
s = sid("val")
check("start ok", post(start(s))[0] == 200)
st, b = post(b"{not json", raw=True)
check("400 MALFORMED_JSON (bad json)", (st, b.get("error")) == (400, "MALFORMED_JSON"), (st, b))
st, b = post(b"[1,2]", raw=True)
check("400 MALFORMED_JSON (not object)", (st, b.get("error")) == (400, "MALFORMED_JSON"), (st, b))
e = transfer(s, 2, 500, 31); del e["amount"]
check("400 MISSING_FIELD (absent)", post(e)[1].get("error") == "MISSING_FIELD")
e = transfer(s, 2, 500, 31); e["geo"] = None
check("400 MISSING_FIELD (null)", post(e)[1].get("error") == "MISSING_FIELD")
for label, amt in [("zero", 0), ("negative", -5), ("float", 10.5), ("string", "100")]:
    st, b = post(transfer(s, 2, amt, 31))
    check(f"400 INVALID_FIELD (amount {label})", (st, b.get("error")) == (400, "INVALID_FIELD"), (st, b))
e = transfer(s, 2, 500, 31, rail="PIGEON")
check("400 INVALID_FIELD (rail)", post(e)[1].get("error") == "INVALID_FIELD")
e = transfer(s, 2, 500, 31); e["ts"] = "yesterday"
check("400 INVALID_FIELD (timestamp)", post(e)[1].get("error") == "INVALID_FIELD")
e = transfer(s, 2, 500, 31); e["type"] = "TELEPORT"
check("400 UNKNOWN_TYPE", post(e)[1].get("error") == "UNKNOWN_TYPE")
e = transfer("NO-SUCH-SESSION-" + RUN, 2, 500, 31)
check("400 UNKNOWN_SESSION", post(e)[1].get("error") == "UNKNOWN_SESSION")
e = transfer(s, 2, 500, 31, acct="A-999")
check("400 UNKNOWN_ACCOUNT", post(e)[1].get("error") == "UNKNOWN_ACCOUNT")
e = transfer(s, 2, 500, 31, rail="INTERNAL", cp="A-999")
check("400 UNKNOWN_ACCOUNT (INTERNAL payee)", post(e)[1].get("error") == "UNKNOWN_ACCOUNT")
st, b = post(transfer(s, 2, 500, 31))
check("invalid events did not consume seq 2", st == 200 and b["decision"] == "APPROVE" and b["balance_after"] == 99500, (st, b))

# ---------------------------------------------------------------- 2. duplicates
st, b1 = post(transfer(s, 2, 500, 31))
check("duplicate returns stored response", st == 200 and b1 == post(transfer(s, 2, 500, 31))[1] and b1["balance_after"] == 99500, b1)
dup = transfer(s, 2, 500, 31); dup["received_at"] = ts(55)
check("duplicate with other received_at is still a duplicate", post(dup)[0] == 200)
st, b = post(transfer(s, 2, 600, 31))
check("409 PAYLOAD_MISMATCH", (st, b.get("error")) == (409, "PAYLOAD_MISMATCH"), (st, b))
check("mismatch changed no state", post(transfer(s, 3, 500, 32))[1]["balance_after"] == 99000)

# ---------------------------------------------------------------- 3. dropped seq / stale
s = sid("gap")
post(start(s, gap=800))
t0 = time.time()
st, b = post(transfer(s, 3, 500, 33))   # seq 2 never arrives
dt = time.time() - t0
check("missing seq: seq 3 answered after the gap timeout", st == 200 and 0.6 < dt < 3.0 and b["decision"] == "APPROVE", (st, round(dt, 2), b))
st, b = post(transfer(s, 2, 500, 31))
check("late copy of skipped seq -> 409 STALE_SEQ", (st, b.get("error")) == (409, "STALE_SEQ"), (st, b))
check("stale event changed nothing", post(transfer(s, 4, 500, 34))[1]["balance_after"] == 99000)

s = sid("ooo")
post(start(s, gap=1500))
out = {}
def go(ev): out[ev["seq"]] = post(ev)
a, b_ = transfer(s, 3, 1000, 33), transfer(s, 2, 1000, 32)
ta = threading.Thread(target=go, args=(a,)); ta.start(); time.sleep(0.05)
tb = threading.Thread(target=go, args=(b_,)); tb.start(); ta.join(); tb.join()
check("out-of-order pair processed in seq order",
      out[2][1].get("balance_after") == 99000 and out[3][1].get("balance_after") == 98000, out)

s = sid("dupwait")
post(start(s, gap=1200))
res = {}
def go2(k, ev): res[k] = post(ev)
ev3 = transfer(s, 3, 500, 33)
t1 = threading.Thread(target=go2, args=("a", ev3)); t1.start(); time.sleep(0.1)
t2 = threading.Thread(target=go2, args=("b", copy.deepcopy(ev3))); t2.start()
t1.join(); t2.join()
check("duplicate arriving while original waits gets the same response", res["a"] == res["b"] and res["a"][0] == 200, res)

# ---------------------------------------------------------------- 4. concurrency
s = sid("conc")
post(start(s, bal=10000, gap=3000))
evs = [transfer(s, i, 1000, 31 + (i % 20), cp=f"X-{i}") for i in range(2, 32)]
for i, ev in enumerate(evs):   # keep ts strictly increasing with seq
    ev["ts"] = ev["received_at"] = f"2026-12-10T22:{31 + i // 2:02d}:{(i % 2) * 20:02d}+06:00"
out = {}
order = evs[::-1]
ths = [threading.Thread(target=go, args=(ev,)) for ev in order]
for t in ths: t.start()
for t in ths: t.join()
dec = [out[i][1].get("decision") for i in range(2, 32)]
reasons = [out[i][1].get("reason_codes") for i in range(2, 32) if out[i][1].get("decision") == "DECLINE"]
check("30 concurrent withdrawals on 10000: exactly 10 approved", dec.count("APPROVE") == 10 and dec.count("DECLINE") == 20, dec)
check("the first 10 seqs are the approved ones", dec[:10] == ["APPROVE"] * 10, dec)
check("declines are INSUFFICIENT_FUNDS", all(r == ["INSUFFICIENT_FUNDS"] for r in reasons), reasons[:2])

# ---------------------------------------------------------------- 5. freeze
s = sid("frz")
post(start(s, [FREEZE_RULE]))
st, b = post(transfer(s, 2, 25000, 31))
check("freeze rule declines with FREEZE action",
      b["decision"] == "DECLINE" and b["actions"] == [{"type": "FREEZE", "account_id": "A-1"}] and b["balance_after"] == 100000, b)
st, b = post(transfer(s, 3, 100, 32))
check("later money-out -> ACCOUNT_FROZEN", b["decision"] == "DECLINE" and b["reason_codes"] == ["ACCOUNT_FROZEN"] and b["matched_rules"] == [] and b["actions"] == [], b)
sal = {"session_id": s, "seq": 4, "ts": ts(33), "received_at": ts(33), "type": "SALARY_CREDIT", "customer": CUST,
       "account_id": "A-1", "amount": 5000, "source": "ACME"}
st, b = post(sal)
check("money in to a frozen account is still credited", b["decision"] == "APPROVE" and b["balance_after"] == 105000, b)

# ---------------------------------------------------------------- 6. hold capacity
s = sid("cap")
post(start(s, [HOLD_RULE], cap=5))
decs = [post(transfer(s, i, 10000, 30 + i, cp=f"X-{i}"))[1] for i in range(2, 8)]
check("first 5 holds are HOLD", [d["decision"] for d in decs[:5]] == ["HOLD"] * 5, [d["decision"] for d in decs])
check("6th hold in the same hour -> APPROVE HOLD_CAPACITY_EXCEEDED, matched_rules kept",
      decs[5]["decision"] == "APPROVE" and decs[5]["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"] and decs[5]["matched_rules"] == ["R-0"], decs[5])
check("balances: 5 reserved + 1 debited", decs[5]["balance_after"] == 40000, decs[5])
st, b = post(transfer(s, 8, 10000, 5, hour=23, cp="X-8"))
check("next Dhaka hour has fresh capacity", b["decision"] == "HOLD", b)

# ---------------------------------------------------------------- 7. verdicts and consequences
s = sid("ver")
post(start(s, [HOLD_RULE, FRAUD_RULE]))
st, b = post(transfer(s, 2, 10000, 31, rail="INTERNAL", cp="A-2", cust=CUST))
check("INTERNAL hold reserves funds", b["decision"] == "HOLD" and b["balance_after"] == 90000, b)
post(verdict(s, 3, 2, "LEGIT", 32))
c2 = dict(CUST, id="C-2")
st, b = post(transfer(s, 4, 1000, 33, acct="A-2", cp="X-9", cust=c2))
check("LEGIT on held INTERNAL credits the receiver (50000 + 10000 - 1000)", b["balance_after"] == 59000, b)
post(verdict(s, 5, 2, "FRAUD", 34))
st, b = post(transfer(s, 6, 100, 35))
check("verdict on an already-resolved hold has no money effect", b["balance_after"] == 89900, b)

s = sid("fraud")
post(start(s, [FRAUD_RULE]))
post(transfer(s, 2, 500, 31, cp="X-BAD"))            # approved, not held
post(verdict(s, 3, 2, "FRAUD", 32))                  # fraud verdict on a transfer that was NOT held
st, b = post(transfer(s, 4, 500, 33, cp="X-BAD"))
check("FRAUD verdict marks payee even if the transfer was not held",
      b["decision"] == "DECLINE" and b["facts"].get("counterparty.confirmed_fraud") is True, b)
st, b = post(transfer(s, 5, 500, 34, cp="X-OK", acct="A-1"))
check("frozen by the confirmed-fraud rule afterwards", b["reason_codes"] == ["ACCOUNT_FROZEN"], b)

# ---------------------------------------------------------------- 8. rules update
s = sid("upd")
post(start(s, [HOLD_RULE]))
bad = {"session_id": s, "seq": 2, "ts": ts(31), "received_at": ts(31), "type": "RULES_UPDATE",
       "rules": {"version": "R-2", "default": {"decision": "APPROVE", "reason": "NONE"},
                 "rules": [{"id": "R-BAD", "priority": 1, "enabled": True,
                            "text": "Be extra careful with customers who seem suspicious."}]}}
st, b = post(bad)
check("unparseable rule -> 422 COMPILATION_FAILED", (st, b.get("error")) == (422, "COMPILATION_FAILED"), (st, b))
st, b = post(transfer(s, 3, 10000, 32))
check("failed update consumed its seq and the old rules stay live", st == 200 and b["decision"] == "HOLD", (st, b))
st, b = post(bad)
check("repeat of the 422 event is a duplicate (same answer)", st == 422, (st, b))

# ---------------------------------------------------------------- 9. isolation
a, b_ = sid("isoA"), sid("isoB")
post(start(a, bal=100000)); post(start(b_, bal=5000))
ra = post(transfer(a, 2, 4000, 31))[1]; rb = post(transfer(b_, 2, 4000, 31))[1]
check("sessions are isolated", ra["balance_after"] == 96000 and rb["balance_after"] == 1000, (ra, rb))

print()
print(f"{sum(results)}/{len(results)} passed")
print("ALL PASS" if all(results) else "SOME FAILED - copy the FAIL lines and send them to me")
