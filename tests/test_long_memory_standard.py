"""Execute only the platform-owned Loop with a scripted transport, never Agent source."""
import io
import json
from pathlib import Path
import runpy
import sys
import unittest
from unittest.mock import patch
from provider import model_protocol_v2 as contract


class LongMemoryStandard(unittest.TestCase):
    def test_read_revision_then_write_uses_only_selected_tools(self):
        context={'capabilities':{'memory_longterm':{'operations':['get','put']}},'harness':{'allowed_tools':['long_memory_get','long_memory_put']},
                 'history':[],'input':{'text':'fixed public test'},'snapshot':{'system':''}}
        models=iter([
            {'type':'tool_use','id':'get1','name':'long_memory_get','input':{'key':'fact'}},
            {'type':'tool_use','id':'put1','name':'long_memory_put','input':{'key':'fact','value':{'total':42},'expected_revision':7}},
            {'type':'text','text':'saved'}])
        observed=[];tools=[]
        def call(op,key=None,value=None,**fields):
            if op=='model.call':
                tools.append([t['name'] for t in fields['tools']]);block=next(models)
                return {'ok':True,'content':[block],'stop_reason':'end_turn' if block['type']=='text' else 'tool_use'}
            observed.append((op,key,value,fields))
            if op=='long_memory.get':return {'ok':True,'record':{'found':True,'revision':7,'value':{'total':41}}}
            return {'ok':True,'receipt':{'operation':'put','key':'fact','applied_revision':8}}
        def trusted(path):
            if path=='/workspace/capability_client.py':return {'call':call}
            if path=='/workspace/model_protocol_v2.py':return vars(contract)
            raise AssertionError('Unexpected guest path')
        output=io.StringIO()
        with patch('runpy.run_path',side_effect=trusted),patch.object(sys,'stdin',io.StringIO(json.dumps(context))),patch.object(sys,'stdout',output):
            source=(Path(__file__).resolve().parents[1]/'examples/standard_loop/agent.py').read_text()
            exec(compile(source,'<trusted-platform-loop>','exec'),{})
        self.assertEqual(observed,[('long_memory.get','fact',None,{}),('long_memory.put','fact',{'total':42},{'expected_revision':7})])
        self.assertTrue(all(t==['long_memory_get','long_memory_put'] for t in tools))
        result=json.loads(output.getvalue());self.assertEqual(result['result']['tool_calls'],2)
    def test_strict_revision_and_bounded_json(self):
        for revision in (True,-1,2**63-1,'1'):
            with self.assertRaises(ValueError):contract.arguments('long_memory_put',{'key':'fact','value':None,'expected_revision':revision})
        with self.assertRaises(ValueError):contract.arguments('long_memory_put',{'key':'fact','value':'x'*1025,'expected_revision':0})
        self.assertEqual(contract.arguments('long_memory_put',{'key':'fact','value':None,'expected_revision':0})['value'],None)
