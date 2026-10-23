import base64
import hashlib
import io
import json
import os
import pathlib
import stat
import subprocess
import sys
import tempfile
import unittest
import zipfile
from unittest.mock import patch
from types import SimpleNamespace

from provider.dependencies import Dependencies, ProvisionAbort, profile, validate_abi, validate_zip
from provider import dependency_guest
from provider.agent_domain import AgentDomain,PROTOCOL
from provider.db import Store

ABI={'python':[3,12],'implementation':'CPython','system':'Linux','machine':'x86_64','libc':['glibc','2.36']}


class Guest:
    def __init__(self,root):self.root=root;self.append_calls=0;self.interrupt=False
    def exec_run(self,args):
        code=args[3]
        if code==dependency_guest.ABI:
            return SimpleNamespace(exit_code=0,output=json.dumps(ABI).encode())
        if code==dependency_guest.APPEND:self.append_calls+=1
        code=code.replace('/workspace',self.root)
        result=subprocess.run([sys.executable,'-I','-c',code,*args[4:]],capture_output=True)
        if self.interrupt and self.append_calls==1:
            raise TimeoutError('controlled response loss after append')
        return SimpleNamespace(exit_code=result.returncode,output=result.stdout)


class DependenciesTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=pathlib.Path(self.tmp.name)
        self.guest=self.root/'guest';self.guest.mkdir()
        self.archive=self.root/'langgraph-v1.zip'
        with zipfile.ZipFile(self.archive,'w') as z:z.writestr('package/mod.py',b'x'*51000)
        self.spec={'id':'langgraph-v1','sha256':hashlib.sha256(self.archive.read_bytes()).hexdigest(),**{k:v for k,v in ABI.items() if k!='libc'}}

    def tearDown(self):self.tmp.cleanup()

    def test_bounded_transport_extracts_and_checks_guest_digest(self):
        instance=Guest(str(self.guest))
        with patch('provider.dependencies.profile',return_value=self.spec):
            result=Dependencies(self.root).install(instance,'langgraph-v1',self.spec['sha256'],lambda:None)
        self.assertGreater(instance.append_calls,1)
        self.assertEqual((self.guest/'vendor/package/mod.py').read_bytes(),b'x'*51000)
        self.assertEqual(result['verified_sha256'],self.spec['sha256'])
        self.assertFalse((self.guest/'dependency.zip').exists())

    def test_unknown_profile_drift_and_bad_abi_fail_before_copy(self):
        with self.assertRaises(ValueError):profile('https://arbitrary/url.zip')
        with self.assertRaises(ValueError):validate_abi({**ABI,'python':[3,13]},self.spec)
        with self.assertRaises(ValueError):validate_abi({**ABI,'libc':['musl','1.2']},self.spec)
        with patch('provider.dependencies.profile',return_value=self.spec):
            with self.assertRaises(ValueError):Dependencies(self.root).install(Guest(str(self.guest)),'langgraph-v1','0'*64,lambda:None)
        self.archive.write_bytes(b'drift')
        with self.assertRaises(ValueError):Dependencies(self.root).checked_path(self.spec)
        self.assertEqual(list(self.guest.iterdir()),[])

    def test_offset_mismatch_rejected_and_lost_response_not_retried(self):
        instance=Guest(str(self.guest))
        self.assertEqual(instance.exec_run(['python3','-I','-c',dependency_guest.INIT]).exit_code,0)
        args=['python3','-I','-c',dependency_guest.APPEND,'0',base64.b64encode(b'abc').decode()]
        self.assertEqual(instance.exec_run(args).exit_code,0)
        self.assertNotEqual(instance.exec_run(args).exit_code,0)
        self.assertEqual((self.guest/'dependency.zip').read_bytes(),b'abc')
        (self.guest/'dependency.zip').unlink()
        lost=Guest(str(self.guest));lost.interrupt=True
        with patch('provider.dependencies.profile',return_value=self.spec):
            with self.assertRaises(TimeoutError):Dependencies(self.root).install(lost,'langgraph-v1',self.spec['sha256'],lambda:None)
        self.assertEqual(lost.append_calls,1)
        self.assertFalse((self.guest/'vendor').exists())

    def test_guest_checksum_mismatch_and_missing_archive_fail_closed(self):
        raw=self.archive.read_bytes()
        (self.guest/'dependency.zip').write_bytes(raw)
        result=Guest(str(self.guest)).exec_run(['python3','-I','-c',dependency_guest.EXTRACT,'0'*64,str(len(raw))])
        self.assertNotEqual(result.exit_code,0)
        self.assertFalse((self.guest/'vendor').exists())
        self.archive.unlink()
        with self.assertRaises(ValueError):Dependencies(self.root).checked_path(self.spec)

    def test_cancel_during_transfer_does_not_extract(self):
        count=0
        def cancel():
            nonlocal count
            count+=1
            if count==3:raise ProvisionAbort('USER_CANCELED')
        with patch('provider.dependencies.profile',return_value=self.spec):
            with self.assertRaises(ProvisionAbort):Dependencies(self.root).install(Guest(str(self.guest)),'langgraph-v1',self.spec['sha256'],cancel)
        self.assertFalse((self.guest/'vendor').exists())

    def test_host_and_guest_reject_traversal_symlinks_and_duplicate_entries(self):
        for name,link in [('../escaped',False),('/absolute',False),('a\\b',False),('link',True),('dup',False)]:
            with self.subTest(name=name):
                target=self.root/(str(abs(hash(name)))+'.zip')
                with zipfile.ZipFile(target,'w') as z:
                    entry=zipfile.ZipInfo(name)
                    if link:entry.external_attr=(stat.S_IFLNK|0o777)<<16
                    z.writestr(entry,b'content')
                    if name=='dup':z.writestr(name,b'again')
                with self.assertRaises(ValueError):validate_zip(target)
                if (self.guest/'vendor').exists():
                    import shutil;shutil.rmtree(self.guest/'vendor')
                raw=target.read_bytes();(self.guest/'dependency.zip').write_bytes(raw)
                value=Guest(str(self.guest)).exec_run(['python3','-I','-c',dependency_guest.EXTRACT,hashlib.sha256(raw).hexdigest(),str(len(raw))])
                self.assertNotEqual(value.exit_code,0)
                self.assertFalse((self.root/'escaped').exists())

    def test_version_binding_and_old_stdlib_hash_remain_compatible(self):
        store=Store(self.root/'db');store.init();store.seed_users({'a':{'token':'x'*40,'role':'user'}})
        domain=AgentDomain(store);asset=domain.asset('a','test');source=b'print(1)';digest=hashlib.sha256(source).hexdigest()
        version=domain.version('a',asset['id'],base64.b64encode(source).decode(),digest,PROTOCOL,'langgraph-v1')
        ws=domain.workspace('a','test')
        revision=domain.revision('a',version['id'],ws['id'],{'runtime_kind':'auto','required_isolation':'dedicated_kernel','timeout_seconds':30})
        eid=domain.submit('a',revision['id'],0,{},'test')
        refs=json.loads(store.query('SELECT request_json FROM infra_executions')[0]['request_json'])['_agent']
        self.assertEqual(refs['dependency_profile'],'langgraph-v1')
        self.assertEqual(refs['model_mode'],'deterministic_stub')
        self.assertEqual(domain.submit('a',revision['id'],0,{},'test'),eid)
        with patch('provider.dependencies.profile',return_value={'sha256':'0'*64}):
            with store.tx() as con:
                with self.assertRaises(ValueError):domain.version_dependency(con,version['id'])
