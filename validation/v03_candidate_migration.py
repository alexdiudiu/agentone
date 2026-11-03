"""Schema upgrade of a private disposable server copy; export digests only."""
import hashlib
import json
import os
import sqlite3
from pathlib import Path

from provider.db import Store


def digest(con, names):
    h = hashlib.sha256()
    for name in names:
        rows = [json.dumps(list(row), sort_keys=True, ensure_ascii=True, default=str, separators=(',', ':'))
                for row in con.execute('SELECT * FROM "' + name.replace('"', '""') + '"')]
        h.update(json.dumps([name, sorted(rows)], separators=(',', ':')).encode())
    return h.hexdigest()


def main():
    root = Path(os.environ['PROVIDER_DATA'])
    with sqlite3.connect(root / 'provider.sqlite3') as con:
        names = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name!='schema_version' ORDER BY name")]
        before = digest(con, names)
        schema = con.execute('SELECT max(version) FROM schema_version').fetchone()[0]
        baseline_providers=con.execute('SELECT count(*) FROM infra_providers').fetchone()[0] if 'infra_providers' in names else 0
        baseline_platform_grants=con.execute("SELECT count(*) FROM owner_grants WHERE permission='platform:manage'").fetchone()[0]
    artifacts = {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
                 for p in (root / 'artifacts').rglob('*') if p.is_file() and not p.is_symlink()}
    store = Store(root)
    store.init()
    store.init()
    with sqlite3.connect(store.path) as con:
        assert con.execute('PRAGMA quick_check').fetchone()[0] == 'ok'
        assert digest(con, names) == before, 'Legacy rows changed during migration'
        assert con.execute('SELECT count(*) FROM infra_providers').fetchone()[0] == baseline_providers
        assert con.execute("SELECT count(*) FROM owner_grants WHERE permission='platform:manage'").fetchone()[0] == baseline_platform_grants
        target_schema = con.execute('SELECT max(version) FROM schema_version').fetchone()[0]
    for path, sha in artifacts.items():
        assert hashlib.sha256((root / path).read_bytes()).hexdigest() == sha
    report = {'passed': True, 'from_schema': schema, 'to_schema': target_schema, 'legacy_tables': len(names),
              'legacy_logical_sha256': before, 'artifact_files_checked': len(artifacts),
              'repeatable': True, 'automatic_platform_grants': False, 'automatic_provider_registration': False}
    (root / 'migration-result.json').write_text(json.dumps(report, indent=2) + '\n')


if __name__ == '__main__':
    main()
