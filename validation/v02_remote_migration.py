"""Upgrade a disposable copy; compare every legacy row and artifact byte."""
import hashlib,json,os,sqlite3
from pathlib import Path
from provider.db import Store

def digest(con,names):
 h=hashlib.sha256()
 for name in names:
  rows=[json.dumps(list(row),sort_keys=True,ensure_ascii=True,default=str,separators=(',',':')) for row in con.execute('SELECT * FROM "'+name+'"')]
  h.update(json.dumps([name,sorted(rows)],separators=(',',':')).encode())
 return h.hexdigest()

def main():
 root=Path(os.environ.get('PROVIDER_DATA','/data'));database=root/'provider.sqlite3'
 con=sqlite3.connect(database);names=[r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name!='schema_version' ORDER BY name")];before=digest(con,names);schema=con.execute('SELECT max(version) FROM schema_version').fetchone()[0];con.close()
 artifacts={str(p.relative_to(root)):hashlib.sha256(p.read_bytes()).hexdigest() for p in (root/'artifacts').rglob('*') if p.is_file() and not p.is_symlink()}
 s=Store(root);s.init();s.init();con=sqlite3.connect(database);assert con.execute('PRAGMA quick_check').fetchone()[0]=='ok';assert digest(con,names)==before
 for name,sha in artifacts.items():assert hashlib.sha256((root/name).read_bytes()).hexdigest()==sha
 report={'passed':True,'from_schema':schema,'to_schema':con.execute('SELECT max(version) FROM schema_version').fetchone()[0],'legacy_tables':len(names),'legacy_logical_sha256':before,'artifact_files_checked':len(artifacts),'repeatable':True};con.close()
 (root/'migration-result.json').write_text(json.dumps(report,indent=2)+'\n')

if __name__=='__main__':main()
