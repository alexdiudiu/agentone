"""Read-only audit of an explicitly named disposable browser fixture DB."""
import argparse,json,sqlite3
from pathlib import Path
parser=argparse.ArgumentParser();parser.add_argument('fixture_root',type=Path);args=parser.parse_args()
con=sqlite3.connect('file:'+str(args.fixture_root/'provider/provider.sqlite3')+'?mode=ro',uri=True);con.row_factory=sqlite3.Row
counts={t:con.execute('SELECT count(*) FROM '+t).fetchone()[0] for t in ['harness_definitions','harness_definition_versions','draft_harness_origins','agent_drafts','infra_executions','long_memory_namespaces','runtime_jobs']}
versions=con.execute("SELECT version,body_json,content_sha256 FROM harness_definition_versions WHERE owner='developer' ORDER BY version").fetchall()
drafts={r['name']:json.loads(r['body_json']) for r in con.execute("SELECT * FROM agent_drafts WHERE owner='developer'")}
checks={'definition_and_instance_counts':counts=={'harness_definitions':2,'harness_definition_versions':3,'draft_harness_origins':3,'agent_drafts':5,'infra_executions':0,'long_memory_namespaces':0,'runtime_jobs':0},'old_version_matches_source':json.loads(versions[0]['body_json'])['system']==drafts['Harness 验证源 Agent']['system'],'edited_instance_independent':drafts['版本一复用 Agent']['system']!=json.loads(versions[0]['body_json'])['system'],'new_version_has_explicit_edit':json.loads(versions[1]['body_json'])['system']==drafts['版本一复用 Agent']['system'],'old_version_second_instance':drafts['窄屏从旧版本创建 Agent']['system']==json.loads(versions[0]['body_json'])['system'],'archived_definition_retains_active_instances':con.execute("SELECT count(*) FROM agent_drafts WHERE owner='operator' AND state='ACTIVE'").fetchone()[0]==2}
assert all(checks.values()),checks
print(json.dumps({'counts':counts,'checks':checks},ensure_ascii=False,indent=2))
