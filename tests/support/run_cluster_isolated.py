"""Run one unittest suite in a preview Pod using an explicitly isolated database.

Run on an authorized AgentOne control node. No credentials leave the Pod or
appear in command arguments, stdout or local files. No business schema changes.
"""
import argparse,pathlib,re,subprocess,shlex
p=argparse.ArgumentParser();p.add_argument('--database',required=True);p.add_argument('--suite',required=True);p.add_argument('--archive',required=True);a=p.parse_args()
if not re.fullmatch(r'agentone_v60_[a-z0-9_]+_test',a.database):p.error('requires an independent agentone_v60_*_test database')
if not re.fullmatch(r'tests\.test_[a-z0-9_]+',a.suite):p.error('requires one unittest module')
def run(argv,**kw):return subprocess.run(argv,check=True,**kw)
# PG credential stays in the PG Pod; createdb touches only the explicit test DB.
run(['kubectl','-n','agentone-data','exec','agentone-pg-0','--','sh','-c',
     'PGPASSWORD="$POSTGRES_PASSWORD" createdb -U "$POSTGRES_USER" '+shlex.quote(a.database)])
root='/tmp/agentone-v60-isolated/'+a.database
run(['kubectl','-n','agentone-system','exec','deploy/agentone-preview-api','--','mkdir','-p',root])
with open(a.archive,'rb') as f:run(['kubectl','-n','agentone-system','exec','-i','deploy/agentone-preview-api','--','tar','xzf','-','-C',root],stdin=f)
code='''import os,sys,urllib.parse
root,dbname,suite=sys.argv[1:]
url=urllib.parse.urlsplit(os.environ['AGENTONE_DB_DSN'])
dsn=urllib.parse.urlunsplit(url._replace(path='/'+dbname))
os.environ['LEDGER_DSN']=dsn;os.environ['AGENTONE_DB_DSN']=dsn
os.chdir(root);sys.path.insert(0,root);sys.path.insert(0,root+'/test_deps')
os.environ['PYTEST_DISABLE_PLUGIN_AUTOLOAD']='1'
from provider.task_ledger import Ledger,ensure_test_database
ensure_test_database(Ledger(dsn).current_database())
import pytest
sys.exit(pytest.main(['-q',suite.replace('.','/')+'.py']))
'''
run(['kubectl','-n','agentone-system','exec','deploy/agentone-preview-api','--','python3','-c',code,root,a.database,a.suite])
