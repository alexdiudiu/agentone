"""Private migration copy audit. Historical runtime bytes are read as data only."""
import json,os,sqlite3
from pathlib import Path
from provider.db import Store
from provider.runtime_assets import select
from validation.v03_candidate_migration import main as migration

def main():
    migration();store=Store();checked=0
    with sqlite3.connect(store.path) as con:
        for raw,sha in con.execute('SELECT binding_json,binding_sha256 FROM publication_harness'):
            from provider.harness_contract import digest
            bundle=json.loads(raw);assert digest(bundle)==sha
            select(bundle['runtime_fingerprints']);checked+=1
    root=Path(os.environ['PROVIDER_DATA']);report=json.loads((root/'migration-result.json').read_text())
    report.update(historical_guest_bundles_checked=checked,historical_guest_code_executed_on_host=False)
    assert report['to_schema']==22
    (root/'preflight-result.json').write_text(json.dumps(report,indent=2)+'\n')

if __name__=='__main__':main()
