import concurrent.futures,json,os,secrets,sqlite3,tempfile,unittest
from dataclasses import asdict
from pathlib import Path
from console.accounts import Accounts,AuthenticationError,RateLimited
from console.v2_client import OwnerClient

class AccountSecurity(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.now=[1000.];self.store=Accounts(Path(self.tmp.name)/'identity',clock=lambda:self.now[0]);self.password=secrets.token_urlsafe(24)
        self.a=self.store.create('alice',self.password,'owner-alice');self.b=self.store.create('bob',self.password,'owner-bob','admin')
    def tearDown(self):self.tmp.cleanup()
    def login(self,name='alice'):return self.store.login(name,self.password,'local-test')
    def test_identity_and_no_plain_credentials_at_rest(self):
        token,csrf,who=self.login();self.assertEqual(who.owner,'owner-alice');self.assertEqual(self.store.authenticate(token,csrf),self.a)
        with sqlite3.connect(self.store.path) as c:
            raw=' '.join(str(c.execute('SELECT * FROM '+table).fetchall()) for table in ['accounts','login_sessions','account_audit'])
        for secret in [token,csrf,self.password]:self.assertNotIn(secret,raw)
        self.assertEqual(os.stat(self.store.path).st_mode&0o777,0o600);self.assertEqual(os.stat(self.store.root).st_mode&0o777,0o700)
    def test_logout_expiry_disable_are_checked_on_every_request(self):
        token,_,_=self.login();self.store.logout(token)
        with self.assertRaises(AuthenticationError):self.store.authenticate(token)
        token,_,_=self.login();self.now[0]+=Accounts.TTL
        with self.assertRaises(AuthenticationError):self.store.authenticate(token)
        self.now[0]=1000;token,_,_=self.login();self.store.disable(self.a.id)
        with self.assertRaises(AuthenticationError):self.store.authenticate(token)
        with self.assertRaises(AuthenticationError):self.login()
    def test_csrf_cannot_be_reused_between_users(self):
        ta,ca,_=self.login();tb,cb,_=self.login('bob')
        with self.assertRaises(AuthenticationError):self.store.authenticate(ta,cb)
        with self.assertRaises(AuthenticationError):self.store.authenticate(tb,ca)
        self.assertEqual(self.store.authenticate(tb,cb).role,'admin')
    def test_login_failures_persist_and_valid_other_user_does_not_reset_source(self):
        for _ in range(4):
            with self.assertRaises(AuthenticationError):self.store.login('nobody',self.password,'attack-source')
        self.store.login('bob',self.password,'attack-source')
        with self.assertRaises(AuthenticationError):self.store.login('nobody',self.password,'attack-source')
        restarted=Accounts(self.store.root,clock=lambda:self.now[0])
        with self.assertRaises(RateLimited):restarted.login('alice',self.password,'attack-source')
        self.now[0]+=61;self.assertEqual(restarted.login('alice',self.password,'attack-source')[2].owner,'owner-alice')
    def test_username_limit_also_applies_across_sources(self):
        for n in range(5):
            with self.assertRaises(AuthenticationError):self.store.login('alice',secrets.token_urlsafe(24),str(n))
        with self.assertRaises(RateLimited):self.store.login('alice',self.password,'fresh-source')
    def test_concurrent_session_capacity_is_atomic(self):
        def attempt(n):
            try:return self.store.login('alice',self.password,'concurrent-'+str(n))[0]
            except RateLimited:return None
        with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:tokens=list(pool.map(attempt,range(12)))
        self.assertEqual(sum(x is not None for x in tokens),8)
    def test_unique_owner_and_legacy_not_implicitly_adopted(self):
        with self.assertRaises(sqlite3.IntegrityError):self.store.create('another',self.password,'owner-alice')
        for owner in ['user-a','lab-builder','../outside']:
            with self.assertRaises(ValueError):self.store.create('newuser',self.password,owner)
    def test_invalid_password_and_forged_session_rejected(self):
        with self.assertRaises(ValueError):self.store.create('newuser','short','new-owner')
        with self.assertRaises(AuthenticationError):self.store.authenticate('not-a-session')
        with self.assertRaises(AuthenticationError):self.store.login('alice',None,'source')
    def test_owner_client_uses_exact_owner_even_for_console_admin(self):
        creds=Path(self.tmp.name)/'users.json';tokens={x:secrets.token_urlsafe(32) for x in ['owner-alice','owner-bob']}
        creds.write_text(json.dumps({k:{'role':'user','token':v} for k,v in tokens.items()}));seen=[]
        client=OwnerClient(creds,lambda path,method,payload,headers:seen.append((path,headers)) or {'ok':True})
        for who in [self.a,self.b]:client.call(who,'/agentone/v1/products')
        self.assertEqual([x[1]['Authorization'] for x in seen],['Bearer '+tokens[self.a.owner],'Bearer '+tokens[self.b.owner]])
        creds.write_text(json.dumps({'owner-bob':{'role':'admin','token':tokens['owner-bob']}}))
        with self.assertRaises(PermissionError):client.call(self.b,'/api/v1/executions')
    def test_owner_client_no_default_identity_or_path_escape(self):
        creds=Path(self.tmp.name)/'users.json';creds.write_text('{}');client=OwnerClient(creds)
        with self.assertRaises(PermissionError):client.call(None,'/agentone/v1/products')
        for route in ['/agentone/v1/../admin','http://external','/api/v1/%2e%2e','/api/v1/x?owner=other']:
            with self.assertRaises(ValueError):client.call(self.a,route)
        with self.assertRaises(ValueError):client.call(self.a,'/agentone/v1/products','POST',{'owner':'other'})
        with self.assertRaises(PermissionError):client.call(self.a,'/agentone/v1/products')

class IdentityHTTP(unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient
        from console.v2_app import create_app
        self.tmp=tempfile.TemporaryDirectory();self.accounts=Accounts(Path(self.tmp.name)/'identity');self.password=secrets.token_urlsafe(24);self.accounts.create('alice',self.password,'owner-alice')
        self.client=TestClient(create_app(self.accounts,('https://console.test',)),base_url='https://console.test');self.headers={'Origin':'https://console.test'}
    def tearDown(self):self.client.close();self.tmp.cleanup()
    def login(self):return self.client.post('/console/v2/api/login',json={'username':'alice','password':self.password},headers=self.headers)
    def test_product_assets_keep_static_boundary_and_csp(self):
        for name,kind in [('shell.js','javascript'),('icons.svg','image/svg+xml')]:
            r=self.client.get('/console/v2/static/'+name)
            self.assertEqual(r.status_code,200)
            self.assertIn(kind,r.headers['content-type'])
            self.assertIn("script-src 'self'",r.headers['content-security-policy'])
            self.assertEqual(r.headers['cache-control'],'no-store')
        for name in ['accounts.py','users.json','ICONS-LICENSE.txt','unknown.js']:
            self.assertEqual(self.client.get('/console/v2/static/'+name).status_code,404)
    def test_login_me_logout_and_secure_cookies(self):
        self.assertEqual(self.client.get('/console/v2/api/me').status_code,401)
        r=self.login();self.assertEqual(r.status_code,200);self.assertEqual(r.json()['user']['owner'],'owner-alice')
        self.assertNotIn(self.password,r.text);self.assertNotIn('agentone_v2_session',r.json())
        cookie=';'.join(r.headers.get_list('set-cookie'));self.assertIn('HttpOnly',cookie);self.assertIn('Secure',cookie);self.assertIn('SameSite=strict',cookie)
        self.assertEqual(self.client.get('/console/v2/api/me').status_code,200)
        self.assertEqual(self.client.post('/console/v2/api/logout',json={},headers=self.headers).status_code,403)
        self.assertEqual(self.client.post('/console/v2/api/logout',json={},headers=self.headers|{'X-CSRF-Token':r.json()['csrf']}).status_code,200)
        self.assertEqual(self.client.get('/console/v2/api/me').status_code,401)
    def test_host_origin_extra_fields_and_body_size(self):
        body={'username':'alice','password':self.password}
        for headers in [{},{'Origin':'https://evil.test'},{'Origin':'https://console.test','Host':'evil.test'}]:
            self.assertEqual(self.client.post('/console/v2/api/login',json=body,headers=headers).status_code,403)
        r=self.client.post('/console/v2/api/login',json=body|{'owner':'owner-bob'},headers=self.headers)
        self.assertEqual(r.status_code,422);self.assertNotIn(self.password,r.text)
        self.assertEqual(self.client.post('/console/v2/api/login',json=body|{'x':'x'*5000},headers=self.headers).status_code,413)
    def test_disabled_account_invalidates_existing_cookie(self):
        r=self.login();self.accounts.disable(r.json()['user']['id']);self.assertEqual(self.client.get('/console/v2/api/me').status_code,401)
    def test_unknown_and_wrong_credentials_have_same_public_error(self):
        a=self.client.post('/console/v2/api/login',json={'username':'nobody','password':self.password},headers=self.headers)
        b=self.client.post('/console/v2/api/login',json={'username':'alice','password':secrets.token_urlsafe(24)},headers=self.headers)
        self.assertEqual((a.status_code,a.json()),(b.status_code,b.json()))

if __name__=='__main__':unittest.main(verbosity=2)
