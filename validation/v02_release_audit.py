"""Read-only postrelease audit of operator-created browser validation data."""
import base64,hashlib,json,sqlite3,subprocess,time
from collections import Counter
from pathlib import Path
from urllib.request import build_opener,ProxyHandler
ROOT=Path('/opt/agent-one-lab');LIVE=Path('/var/lib/agent-one-lab')

def main():
 active=json.loads(Path('/etc/agent-one-lab/v02-active-release.json').read_text());backup=Path(active['backup'])
 current=sqlite3.connect('file:'+str(LIVE/'provider.sqlite3')+'?mode=ro',uri=True);current.row_factory=sqlite3.Row
 assert current.execute('PRAGMA quick_check').fetchone()[0]=='ok';assert current.execute('SELECT max(version) FROM schema_version').fetchone()[0]==9
 assert current.execute("SELECT count(*) FROM infra_executions WHERE state NOT IN ('SUCCEEDED','FAILED','CANCELED')").fetchone()[0]==0
 assert current.execute("SELECT count(*) FROM runtime_leases WHERE state!='RELEASED'").fetchone()[0]==0
 for unit in ('agentone-provider-lab.service','agentone-console-lab.service','agentone-vm-broker.service'):
  subprocess.run(['systemctl','is-active','--quiet',unit],check=True);subprocess.run(['systemctl','is-enabled','--quiet',unit],check=True)
 for name,kind in [('agentone-provider-lab-api-1','provider'),('agentone-provider-lab-worker-1','provider'),('agentone-console-lab-console-1','console')]:
  assert subprocess.check_output(['docker','inspect',name,'--format','{{.Image}}'],text=True).strip()==active['images'][kind]
 assert time.time()-(LIVE/'worker-heartbeat').stat().st_mtime<10
 with build_opener(ProxyHandler({})).open('http://127.0.0.1:18100/health',timeout=5) as r:assert json.load(r)['status']=='ok'
 old=sqlite3.connect(backup/'provider-consistent.sqlite3');tables=[r[0] for r in old.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name!='schema_version'")]
 for table in tables:
  before=Counter(tuple(r) for r in old.execute('SELECT * FROM "'+table+'"'));after=Counter(tuple(r) for r in current.execute('SELECT * FROM "'+table+'"'));assert not before-after
 artifacts=old.execute('SELECT path,sha256 FROM artifacts').fetchall()
 for name,sha in artifacts:assert hashlib.sha256((LIVE/name).read_bytes()).hexdigest()==sha
 old.close()
 owner='v02-developer';draft=current.execute('SELECT * FROM agent_drafts WHERE owner=?',(owner,)).fetchone();assert draft and draft['mode']=='configured'
 pub=current.execute('SELECT * FROM conversation_publications WHERE id=?',(draft['default_publication_id'],)).fetchone();assert pub['state']=='ONLINE'
 conv=current.execute('SELECT * FROM conversations WHERE owner=? AND publication_id=? ORDER BY created_at LIMIT 1',(owner,pub['id'])).fetchone()
 debug=current.execute("SELECT c.* FROM conversations c JOIN draft_releases r ON r.publication_id=c.publication_id WHERE c.owner=? AND r.purpose='debug' ORDER BY c.created_at LIMIT 1",(owner,)).fetchone();assert debug
 for field in ('workspace_id','memory_id','session_id'):assert conv[field]!=debug[field]
 turns=current.execute('SELECT * FROM conversation_turns WHERE conversation_id=? ORDER BY created_at',(conv['id'],)).fetchall();assert len(turns)==3 and all(t['state']=='SUCCEEDED' for t in turns)
 checks=[];model_calls=0;mcp_calls=0
 for index,(turn,total) in enumerate(zip(turns,(450,600,500))):
  output=json.loads(current.execute('SELECT output_json FROM conversation_results WHERE execution_id=?',(turn['execution_id'],)).fetchone()[0]);answer=output['assistant_message'];assert 'MVP-体验' in answer and str(total) in answer
  if index:assert str((450,600)[index-1]) in answer and str(abs(total-(450,600)[index-1])) in answer
  snapshot=current.execute('SELECT files_json FROM workspace_snapshots WHERE execution_id=?',(turn['execution_id'],)).fetchone();files=json.loads(snapshot[0]);assert base64.b64decode(files['data.csv'])==('amount\n'+str(total)+'\n').encode()
  report=base64.b64decode(files['report.md']);assert 'MVP-体验' in report.decode() and str(total) in report.decode()
  activities=output['result']['tool_events'];assert any(t['name']=='summarize_csv' and t['status']=='OK' for t in activities) and any(t['name']=='write_file' and t['status']=='OK' for t in activities)
  calls=current.execute("SELECT kind,status,response_json FROM external_calls WHERE execution_id=?",(turn['execution_id'],)).fetchall()
  models=[c for c in calls if c['kind']=='model'];assert all(c['status']=='OK' and json.loads(c['response_json'])['real_model_call'] for c in models)
  model_calls+=len(models);mcp_calls+=sum(c['kind']=='mcp' and c['status']=='OK' for c in calls)
  checks.append({'execution_id':turn['execution_id'],'total':total,'real_model_calls':len(models),'tool_calls':output['result']['tool_calls'],'report_sha256':hashlib.sha256(report).hexdigest(),'history_semantics_passed':True})
 assert mcp_calls>=1
 identity=sqlite3.connect('file:/var/lib/agent-one-console-v02/accounts.sqlite3?mode=ro',uri=True)
 assert identity.execute("SELECT count(*) FROM product_requests WHERE state='PENDING'").fetchone()[0]==0
 assert current.execute("SELECT count(*) FROM conversations WHERE owner='v02-reviewer'").fetchone()[0]==0
 report={'passed':True,'scope':'read-only audit of real browser-created draft/debug/publish/three-turn model data; UI interaction checks recorded separately','schema':9,'production_cutover':True,'legacy_business_tables_retained':len(tables),'legacy_artifact_files_retained':len(artifacts),'published_conversation_id':conv['id'],'debug_conversation_id':debug['id'],'debug_state_isolated':True,'checks':checks,'confirmed_model_calls':model_calls,'real_mcp_calls':mcp_calls,'no_unknown_model_results':True,'pending_submissions':0,'unreleased_leases':0,'services_active_and_enabled':True,'running_images_match_manifest':True,'worker_heartbeat_fresh':True,'reviewer_conversations':0,'images':active['images']}
 out=ROOT/'releases'/'v02-browser-release-audit.json';out.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n');print(json.dumps({'public_result':str(out),'passed':True}))

if __name__=='__main__':main()
