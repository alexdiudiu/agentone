"""Capture an unused preview guest, then verify restart/disable cleanup.

The operator restarts/disables the preview controller between the two modes.
This probe does not alter ledger states or delete runtime resources itself.
"""
import argparse
import json
import time

from agentone import config
from agentone.runtime import CubeRuntime
from provider.task_ledger import Ledger

parser = argparse.ArgumentParser()
parser.add_argument("mode", choices=("capture", "verify"))
parser.add_argument("--receipt", required=True)
args = parser.parse_args()
ledger = Ledger(config.DB_DSN)
assert ledger.current_database() == "agentone_preview"
adapter = CubeRuntime()
if args.mode == "capture":
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        with ledger._tx() as con:
            rows = con.run("""SELECT id,job_id,runtime_ref FROM runtime_pool_entries
                               WHERE state='READY' AND expires_at>now()
                               ORDER BY created_at LIMIT 1""")
        if rows:
            break
        time.sleep(.5)
    assert rows, "unused ready guest unavailable"
    entry, job, ref = rows[0]
    assert adapter.observe(ref) is True
    with open(args.receipt, "x") as output:
        json.dump({"entry": entry, "job": job, "ref": ref}, output)
    print("captured an unused live guest")
else:
    receipt = json.load(open(args.receipt))
    deadline = time.monotonic() + 180
    absent = False
    while time.monotonic() < deadline:
        job = ledger.get(receipt["job"])
        with ledger._tx() as con:
            state = con.run("SELECT state FROM runtime_pool_entries WHERE id=:i",
                            i=receipt["entry"])[0][0]
        absent = adapter.inspect(receipt["ref"]).get("status") == "missing"
        if job["release_state"] == "RELEASED" and state == "RETIRED" and absent:
            break
        time.sleep(1)
    assert job["release_state"] == "RELEASED", job["release_state"]
    assert state == "RETIRED", state
    assert absent, "guest still exists or observation unknown"
    print(json.dumps({**receipt, "released": True, "actually_absent": True}))
