"""Pending-only Memory payloads; ACK keeps a digest, never a cached private result."""
import hashlib,json,re,time
from fastapi import HTTPException

class MemoryJournal:
    def __init__(self,accounts):
        self.accounts=accounts
        with accounts.tx() as con:con.execute('''CREATE TABLE IF NOT EXISTS memory_requests(
            account_id TEXT NOT NULL REFERENCES accounts(id),owner TEXT NOT NULL,request_key TEXT NOT NULL,
            agent_id TEXT NOT NULL,request_hash TEXT NOT NULL,payload TEXT,state TEXT NOT NULL,created_at REAL NOT NULL,
            PRIMARY KEY(account_id,request_key))''')
    def reserve(self,who,key,agent,body):
        if not re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}',key):raise HTTPException(422,'请求键无效')
        raw=json.dumps(body,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False)
        digest=hashlib.sha256(raw.encode()).hexdigest()
        with self.accounts.tx() as con:
            old=con.execute('SELECT * FROM memory_requests WHERE account_id=? AND request_key=?',(who.id,key)).fetchone()
            if old:
                if old['agent_id']!=agent or old['request_hash']!=digest:raise HTTPException(409,'原请求键不能用于不同内容')
                if old['state']=='ACK':raise HTTPException(409,'原请求已确认，请刷新记忆状态')
                return
            if con.execute("SELECT 1 FROM memory_requests WHERE owner=? AND state='PENDING'",(who.owner,)).fetchone():raise HTTPException(409,'请先确认待处理的长期记忆请求')
            con.execute('INSERT INTO memory_requests VALUES(?,?,?,?,?,?,?,?)',(who.id,who.owner,key,agent,digest,raw,'PENDING',time.time()))
    def pending(self,who):
        with self.accounts.tx() as con:
            return [dict(r) for r in con.execute("SELECT request_key,agent_id,created_at FROM memory_requests WHERE account_id=? AND state='PENDING' ORDER BY created_at",(who.id,))]
    def owner_pending(self,who):
        with self.accounts.tx() as con:return bool(con.execute("SELECT 1 FROM memory_requests WHERE owner=? AND state='PENDING'",(who.owner,)).fetchone())
    def get(self,who,key):
        with self.accounts.tx() as con:
            row=con.execute("SELECT agent_id,payload FROM memory_requests WHERE account_id=? AND request_key=? AND state='PENDING'",(who.id,key)).fetchone()
            if not row:raise HTTPException(404,'待确认记忆请求不存在')
            return row['agent_id'],json.loads(row['payload'])
    def ack(self,who,key):
        with self.accounts.tx() as con:
            if not con.execute("UPDATE memory_requests SET state='ACK',payload=NULL WHERE account_id=? AND request_key=? AND state='PENDING'",(who.id,key)).rowcount:raise HTTPException(404,'待确认记忆请求不存在')
