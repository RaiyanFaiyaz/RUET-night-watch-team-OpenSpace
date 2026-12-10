"""Replay Night 0 against a running service.

Usage:  python tools/replay.py https://your-service.onrender.com
        python tools/replay.py http://localhost:8080
"""
import json, sys, threading, time, urllib.error, urllib.request
from pathlib import Path

base = (sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8080").rstrip("/")
night = json.loads((Path(__file__).parent / "Night_Watch_Night_0.json").read_text())
deliveries = night["deliveries"]


def get(path):
    with urllib.request.urlopen(base + path, timeout=90) as r:
        return r.status, json.loads(r.read())


def post(event):
    req = urllib.request.Request(base + "/decide", json.dumps(event).encode(),
                                 {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


print("health:", get("/health"))
# Use a fresh session id so the replay can be repeated on the same server.
sid = f"REPLAY-{int(time.time())}"
for d in deliveries:
    d["event"]["session_id"] = sid

results = {}
def run(d):
    results[d["event"]["seq"]] = post(d["event"])

i = 0
while i < len(deliveries):
    d = deliveries[i]
    if d["wave"] == "ooo":
        block = [x for x in deliveries if x["wave"] == "ooo"]
        by_seq = {x["event"]["seq"]: x for x in block}
        threads = []
        for s in night["waves"][0]["order"]:
            t = threading.Thread(target=run, args=(by_seq[s],)); t.start()
            threads.append(t); time.sleep(0.05)
        for t in threads: t.join()
        i += len(block)
    else:
        run(d); i += 1

ok = True
for d in deliveries:
    seq = d["event"]["seq"]; status, body = results[seq]
    exp = d["body"]
    bad = [k for k in exp if k != "explanation" and body.get(k) != exp[k]]
    good = status == d["status"] and not bad
    ok &= good
    print(f"seq {seq} {d['event']['type']:<13} {'OK' if good else 'DIFF ' + str(bad) + ' got ' + json.dumps(body)}")
print("\nALL MATCH" if ok else "\nMISMATCH")
sys.exit(0 if ok else 1)
