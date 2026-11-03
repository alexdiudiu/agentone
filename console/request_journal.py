"""Durable account-scoped submission recovery; no tokens or cached private results."""
import json,re,time
from fastapi import HTTPException

class RequestJournal:
 def __init__(self,accounts,table="product_requests"):
  if table not in {"product_requests","platform_requests"}:raise ValueError("Invalid journal table")
  self.table=table
  self.accounts=accounts
  with accounts.tx() as c:
   c.execute(f'''CREATE TABLE IF NOT EXISTS {self.table}(account_id TEXT NOT NULL REFERENCES accounts(id),request_key TEXT NOT NULL,path TEXT NOT NULL,payload TEXT NOT NULL,state TEXT NOT NULL,created_at REAL NOT NULL,PRIMARY KEY(account_id,request_key))''')
 def reserve(self,who,key,path,payload):
  if not re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}',key):raise HTTPException(422,'请求键无效')
  raw=json.dumps(payload,sort_keys=True,ensure_ascii=False,separators=(',',':'),allow_nan=False)
  with self.accounts.tx() as c:
   old=c.execute(f'SELECT * FROM {self.table} WHERE account_id=? AND request_key=?',(who.id,key)).fetchone()
   if old:
    if old['path']!=path or old['payload']!=raw:raise HTTPException(409,'原请求键不能用于不同内容')
    return
   if c.execute(f"SELECT 1 FROM {self.table} WHERE account_id=? AND state='PENDING'",(who.id,)).fetchone():raise HTTPException(409,'请先确认待处理请求')
   c.execute(f"DELETE FROM {self.table} WHERE account_id=? AND state='ACK' AND created_at<?",(who.id,time.time()-86400))
   if c.execute(f'SELECT count(*) FROM {self.table} WHERE account_id=?',(who.id,)).fetchone()[0]>=256:raise HTTPException(429,'请求日志配额已满')
   c.execute(f"INSERT INTO {self.table} VALUES(?,?,?,?,'PENDING',?)",(who.id,key,path,raw,time.time()))
 def pending(self,who):
  with self.accounts.tx() as c:
   rows=c.execute(f"SELECT request_key,path,created_at FROM {self.table} WHERE account_id=? AND state='PENDING'",(who.id,)).fetchall()
   return [dict(r) for r in rows]
 def get(self,who,key):
  with self.accounts.tx() as c:
   row=c.execute(f'SELECT * FROM {self.table} WHERE account_id=? AND request_key=?',(who.id,key)).fetchone()
   if not row:raise HTTPException(404,'请求不存在')
   return row['path'],json.loads(row['payload'])
 def acknowledge(self,who,key):
  with self.accounts.tx() as c:
   if not c.execute(f"UPDATE {self.table} SET state='ACK' WHERE account_id=? AND request_key=? AND state='PENDING'",(who.id,key)).rowcount:raise HTTPException(404,'待确认请求不存在')
 def scrub_conversation(self,who,ref):
  with self.accounts.tx() as c:
   c.execute(f"UPDATE {self.table} SET payload='{{}}' WHERE account_id=? AND state='ACK' AND (path LIKE ? OR path LIKE ?)",(who.id,'conversations/'+ref+'/%','endpoints/%/conversations/'+ref+'/turns'))
 def scrub_knowledge(self,who):
  with self.accounts.tx() as c:
   c.execute(f"UPDATE {self.table} SET payload='{{}}' WHERE account_id=? AND state='ACK' AND (path='knowledge' OR path LIKE 'knowledge/%')",(who.id,))
