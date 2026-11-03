"""Independent durable deletion floors. Contains identifiers and versions, never values."""
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import time
from .db import Conflict

ZERO='0'*64
FIELDS={'namespace_id','owner','agent_id','key','revision'}

class LedgerUnavailable(Conflict):pass


def encoded(value):return json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=True).encode()


class ForgetLedger:
    def __init__(self,path):self.path=Path(path)

    @classmethod
    def configured(cls):
        path=os.environ.get('PROVIDER_MEMORY_LEDGER')
        return cls(path) if path else None

    @staticmethod
    def sync_directory(path):
        fd=os.open(path,os.O_RDONLY)
        try:os.fsync(fd)
        finally:os.close(fd)

    @classmethod
    def initialize(cls,path):
        # Operational action only, never called by API startup or request handling.
        path=Path(path);path.mkdir(mode=0o700,exist_ok=False)
        for name,raw in [('ledger.jsonl',b''),('lock',b''),('head.json',encoded({'seq':0,'hash':ZERO}))]:
            with (path/name).open('xb') as stream:stream.write(raw);stream.flush();os.fsync(stream.fileno())
            (path/name).chmod(0o600)
        cls.sync_directory(path)
        cls.sync_directory(path.parent)
        return cls(path)

    @contextlib.contextmanager
    def locked(self):
        try:
            if not self.path.is_absolute() or self.path.is_symlink() or not self.path.is_dir():raise ValueError()
            for name in ('lock','ledger.jsonl','head.json'):
                p=self.path/name
                if p.is_symlink() or not p.is_file():raise ValueError()
            with (self.path/'lock').open('r+b') as lock:
                fcntl.flock(lock,fcntl.LOCK_EX)
                yield
        except (OSError,ValueError,KeyError,TypeError,json.JSONDecodeError):
            raise LedgerUnavailable('Memory deletion ledger unavailable; keep access closed and repair offline') from None

    def save_head(self,head):
        tmp=self.path/'head.next'
        if tmp.is_symlink():raise ValueError()
        with tmp.open('wb') as stream:stream.write(encoded(head));stream.flush();os.fsync(stream.fileno())
        os.replace(tmp,self.path/'head.json');self.sync_directory(self.path)

    def read_locked(self):
        head=json.loads((self.path/'head.json').read_bytes())
        if set(head)!={'seq','hash'} or type(head['seq']) is not int or head['seq']<0:raise ValueError()
        rows=[];previous=ZERO
        with (self.path/'ledger.jsonl').open('rb') as stream:
            for raw in stream:
                if len(raw)>4096 or not raw.endswith(b'\n'):raise ValueError()
                row=json.loads(raw)
                if set(row)!=FIELDS|{'seq','previous','hash'}:raise ValueError()
                content={k:v for k,v in row.items() if k!='hash'}
                if type(row['seq']) is not int or row['seq']!=len(rows)+1 or row['previous']!=previous or row['hash']!=hashlib.sha256(encoded(content)).hexdigest():raise ValueError()
                if any(type(row[k]) is not str or not 1<=len(row[k])<=128 for k in ('namespace_id','owner','agent_id')):raise ValueError()
                from .long_memory import valid_key,revision
                valid_key(row['key']);revision(row['revision'])
                if row['revision']==0:raise ValueError()
                rows.append(row);previous=row['hash']
        if head['seq']>len(rows) or head['hash']!=(rows[head['seq']-1]['hash'] if head['seq'] else ZERO):raise ValueError()
        current={'seq':len(rows),'hash':previous}
        # A full fsynced event with an old head is a valid interrupted append.
        if current!=head:self.save_head(current)
        return rows,current

    def read(self):
        with self.locked():return self.read_locked()

    def seed_existing_deletions(self,con):
        """Offline adoption only: include deletions confirmed before the ledger existed."""
        rows,_=self.read()
        known={(r['namespace_id'],r['key'],r['revision']) for r in rows}
        events=con.execute('''SELECT n.id AS namespace_id,n.owner,n.agent_id,a.key,max(a.revision) AS revision
            FROM long_memory_audit a JOIN long_memory_namespaces n ON n.id=a.namespace_id
            WHERE a.operation='delete' GROUP BY n.id,a.key''').fetchall()
        added=0
        for r in events:
            event=dict(r)
            if (event['namespace_id'],event['key'],event['revision']) not in known:self.append(event);added+=1
        return added

    def append(self,event):
        if set(event)!=FIELDS:raise ValueError('Invalid deletion floor')
        with self.locked():
            rows,head=self.read_locked()
            row=event|{'seq':head['seq']+1,'previous':head['hash']}
            row['hash']=hashlib.sha256(encoded(row)).hexdigest()
            with (self.path/'ledger.jsonl').open('ab') as stream:
                stream.write(encoded(row)+b'\n');stream.flush();os.fsync(stream.fileno())
            self.save_head({'seq':row['seq'],'hash':row['hash']})
            return row['seq']

    def reconcile(self,con,owner=None,agent_id=None):
        rows,head=self.read();floors={}
        for row in rows:
            if owner is not None and (row['owner'],row['agent_id'])!=(owner,agent_id):continue
            scope=(row['owner'],row['agent_id'],row['namespace_id'],row['key'])
            if scope not in floors or row['revision']>floors[scope]['revision']:floors[scope]=row
        applied=0
        for (who,agent,namespace,key),row in floors.items():
            if not con.execute('SELECT 1 FROM agent_products WHERE id=? AND owner=?',(agent,who)).fetchone():continue
            ns=con.execute('SELECT * FROM long_memory_namespaces WHERE owner=? AND agent_id=?',(who,agent)).fetchone()
            if ns is None:
                con.execute('INSERT INTO long_memory_namespaces VALUES(?,?,?,?)',(namespace,who,agent,time.time()))
            elif ns['id']!=namespace:raise LedgerUnavailable('Restored Memory namespace differs from deletion ledger')
            current=con.execute('SELECT revision,state FROM long_memory_records WHERE namespace_id=? AND key=?',(namespace,key)).fetchone()
            if current and (current['revision']>row['revision'] or current['revision']==row['revision'] and current['state']=='DELETED'):continue
            now=time.time()
            con.execute('''INSERT INTO long_memory_records VALUES(?,?,NULL,?,'DELETED','restore',?,NULL,NULL,?,?)
                ON CONFLICT(namespace_id,key) DO UPDATE SET value_json=NULL,revision=excluded.revision,state='DELETED',
                writer_kind='restore',writer_id=excluded.writer_id,source_conversation_id=NULL,source_execution_id=NULL,updated_at=excluded.updated_at''',
                (namespace,key,row['revision'],who,now,now))
            applied+=1
        return {'ledger_seq':head['seq'],'ledger_hash':head['hash'],'deletion_floors':len(floors),'applied':applied}


def reconcile(con,owner=None,agent_id=None):
    ledger=ForgetLedger.configured()
    return ledger.reconcile(con,owner,agent_id) if ledger else None
