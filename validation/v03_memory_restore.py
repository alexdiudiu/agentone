"""Offline restore gate. Requires independently preserved latest ledger; never copies old DB over live data."""
import argparse
import json
import os
from pathlib import Path
from provider.db import Store
from provider.memory_forget import ForgetLedger


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--initialize-ledger');parser.add_argument('--data');parser.add_argument('--expected-head');parser.add_argument('--seed-existing-deletions',action='store_true')
    args=parser.parse_args()
    if args.initialize_ledger:
        if args.data or args.expected_head:parser.error('Initialize and restore are separate actions')
        ledger=ForgetLedger.initialize(args.initialize_ledger);print(json.dumps(ledger.read()[1]));return
    if args.seed_existing_deletions:
        ledger=ForgetLedger.configured()
        if not args.data or not ledger or args.expected_head:parser.error('Offline adoption requires data and configured ledger')
        with Store(args.data).tx() as con:added=ledger.seed_existing_deletions(con)
        print(json.dumps({'adopted_deletion_floors':added,'checkpoint':ledger.read()[1]}));return
    if not args.data or not args.expected_head:parser.error('Restore requires isolated data path and trusted latest ledger head JSON')
    ledger=ForgetLedger.configured()
    if ledger is None:parser.error('PROVIDER_MEMORY_LEDGER must point at the latest independently preserved journal')
    expected=json.loads(Path(args.expected_head).read_text())
    _,head=ledger.read()
    if expected!=head:raise SystemExit('Deletion ledger differs from trusted checkpoint; keep service closed')
    store=Store(args.data);store.init()
    with store.tx() as con:
        first=ledger.reconcile(con)
        report=ledger.reconcile(con)
        if con.execute('PRAGMA quick_check').fetchone()[0]!='ok':raise SystemExit('Restored database check failed')
    print(json.dumps({'passed':True,'first_replay_applied':first['applied'],'repeat_replay_applied':report['applied'],'checkpoint':head,'scope':'long_memory_current_values_only','physical_erasure':False}))


if __name__=='__main__':main()
