"""V2 local account/session store. Not mounted into the legacy Console."""
import contextlib
import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

class AuthenticationError(Exception):
    pass
class RateLimited(AuthenticationError):
    pass

@dataclass(frozen=True)
class Principal:
    id: str
    username: str
    owner: str
    role: str


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()

def password_hash(password, salt):
    if not isinstance(password,str) or not 12<=len(password)<=128 or len(password.encode())>512:
        raise ValueError('Password must contain 12–128 characters')
    return hashlib.scrypt(password.encode(),salt=bytes.fromhex(salt),n=16384,r=8,p=1,dklen=32,maxmem=33554432).hex()

class Accounts:
    TTL=8*3600
    def __init__(self,root,clock=time.time):
        self.root=Path(root);self.root.mkdir(parents=True,mode=0o700,exist_ok=True)
        if self.root.is_symlink():raise ValueError('Account directory cannot be a symlink')
        self.root.chmod(0o700);self.path=self.root/'accounts.sqlite3';self.clock=clock
        if self.path.is_symlink():raise ValueError('Account DB cannot be a symlink')
        fd=os.open(self.path,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600);os.fchmod(fd,0o600);os.close(fd)
        with self.tx() as c:
            c.executescript('''CREATE TABLE IF NOT EXISTS accounts(id TEXT PRIMARY KEY,username TEXT UNIQUE NOT NULL,owner TEXT UNIQUE NOT NULL,role TEXT NOT NULL,salt TEXT NOT NULL,password_hash TEXT NOT NULL,enabled INTEGER NOT NULL,created_at REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS login_sessions(token_hash TEXT PRIMARY KEY,account_id TEXT NOT NULL REFERENCES accounts(id),csrf_hash TEXT NOT NULL,expires_at REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS login_failures(subject TEXT PRIMARY KEY,count INTEGER NOT NULL,window_start REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS account_audit(seq INTEGER PRIMARY KEY,account_id TEXT,action TEXT NOT NULL,created_at REAL NOT NULL);''')
        self.dummy_salt=secrets.token_hex(16);self.dummy_hash=password_hash(secrets.token_urlsafe(24),self.dummy_salt)
    @contextlib.contextmanager
    def tx(self):
        c=sqlite3.connect(self.path,timeout=10);c.row_factory=sqlite3.Row;c.execute('PRAGMA foreign_keys=ON')
        try:c.execute('BEGIN IMMEDIATE');yield c;c.commit()
        except BaseException:c.rollback();raise
        finally:c.close()
    @staticmethod
    def public(row):
        return Principal(**{k:row[k] for k in ('id','username','owner','role')})
    def create(self,username,password,owner,role='developer'):
        if not re.fullmatch(r'[a-z][a-z0-9_.-]{2,63}',username or ''):raise ValueError('Invalid username')
        if not re.fullmatch(r'[A-Za-z0-9_-]{3,64}',owner or '') or owner in {'user-a','user-b','admin','lab-builder'}:raise ValueError('Explicit non-legacy owner required')
        if role not in {'developer','admin'}:raise ValueError('Invalid role')
        salt=secrets.token_hex(16);hashed=password_hash(password,salt);ref='acct-'+secrets.token_hex(16)
        with self.tx() as c:
            c.execute('INSERT INTO accounts VALUES(?,?,?,?,?,?,1,?)',(ref,username,owner,role,salt,hashed,self.clock()))
            c.execute('INSERT INTO account_audit(account_id,action,created_at) VALUES(?,?,?)',(ref,'CREATE',self.clock()))
            return self.public(c.execute('SELECT * FROM accounts WHERE id=?',(ref,)).fetchone())
    def login(self,username,password,source):
        if not isinstance(username,str) or len(username)>64 or not isinstance(source,str) or len(source)>128:raise AuthenticationError('Invalid credentials')
        subjects=[digest('source:'+source),digest('username:'+username)];now=self.clock();failure=False;result=None
        with self.tx() as c:
            c.execute('DELETE FROM login_failures WHERE window_start<=?',(now-60,));c.execute('DELETE FROM login_sessions WHERE expires_at<=?',(now,))
            for subject in subjects:
                row=c.execute('SELECT count FROM login_failures WHERE subject=?',(subject,)).fetchone()
                if row and row['count']>=5:raise RateLimited('Try again later')
            if c.execute('SELECT count(*) FROM login_failures').fetchone()[0]>=1024:raise RateLimited('Try again later')
            row=c.execute('SELECT * FROM accounts WHERE username=?',(username,)).fetchone()
            try:hashed=password_hash(password,row['salt'] if row else self.dummy_salt)
            except (ValueError,TypeError):hashed=''
            valid=hmac.compare_digest(hashed,row['password_hash'] if row else self.dummy_hash)
            if not row or not row['enabled'] or not valid:
                for subject in subjects:c.execute('INSERT INTO login_failures VALUES(?,1,?) ON CONFLICT(subject) DO UPDATE SET count=count+1',(subject,now))
                failure=True
            else:
                if c.execute('SELECT count(*) FROM login_sessions WHERE account_id=?',(row['id'],)).fetchone()[0]>=8 or c.execute('SELECT count(*) FROM login_sessions').fetchone()[0]>=256:raise RateLimited('Session capacity reached')
                # Do not clear the source bucket: another valid user must not reset a shared attacker's failures.
                c.execute('DELETE FROM login_failures WHERE subject=?',(subjects[1],))
                token=secrets.token_urlsafe(32);csrf=secrets.token_urlsafe(32)
                c.execute('INSERT INTO login_sessions VALUES(?,?,?,?)',(digest(token),row['id'],digest(csrf),now+self.TTL))
                c.execute('INSERT INTO account_audit(account_id,action,created_at) VALUES(?,?,?)',(row['id'],'LOGIN',now))
                result=(token,csrf,self.public(row))
        if failure:raise AuthenticationError('Invalid credentials')
        return result
    def authenticate(self,token,csrf=None):
        if not isinstance(token,str) or not re.fullmatch(r'[A-Za-z0-9_-]{32,128}',token):raise AuthenticationError('Login required')
        with self.tx() as c:
            row=c.execute('SELECT a.*,s.csrf_hash FROM login_sessions s JOIN accounts a ON a.id=s.account_id WHERE s.token_hash=? AND s.expires_at>? AND a.enabled=1',(digest(token),self.clock())).fetchone()
            if not row:raise AuthenticationError('Login required')
            if csrf is not None and (not isinstance(csrf,str) or not csrf or not hmac.compare_digest(digest(csrf),row['csrf_hash'])):raise AuthenticationError('CSRF denied')
            return self.public(row)
    def logout(self,token):
        with self.tx() as c:c.execute('DELETE FROM login_sessions WHERE token_hash=?',(digest(token),))
    def disable(self,account_id):
        with self.tx() as c:
            if not c.execute('UPDATE accounts SET enabled=0 WHERE id=?',(account_id,)).rowcount:raise ValueError('Account not found')
            c.execute('DELETE FROM login_sessions WHERE account_id=?',(account_id,))
            c.execute('INSERT INTO account_audit(account_id,action,created_at) VALUES(?,?,?)',(account_id,'DISABLE',self.clock()))
