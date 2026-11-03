"""Run trusted platform Loop with scripted transport; no guest code or real model."""
import io,json,sys,unittest
from pathlib import Path
from unittest.mock import patch
from provider import model_protocol_v2 as contract

class StandardResources(unittest.TestCase):
    def test_knowledge_business_results_and_fixed_skill_reach_model_with_selected_tools_only(self):
        system='Be accurate.\n\n## Skill: expense-review (version 1)\nCite policy and paragraph.'
        context={'capabilities':{'knowledge':{'operations':['search']},'mcp_business':{'operations':['expense_check']}},
                 'harness':{'allowed_tools':['knowledge_search','business_expense_check']},'snapshot':{'system':system},'history':[],'input':{'text':'Hotel 600 CNY'}}
        observed=[];model=[]
        def call(op,key=None,value=None,**fields):
            if op=='model.call':
                model.append(fields)
                if len(model)==1:return {'ok':True,'stop_reason':'tool_use','content':[
                    {'type':'tool_use','id':'k1','name':'knowledge_search','input':{'query':'hotel'}},
                    {'type':'tool_use','id':'b1','name':'business_expense_check','input':{'category':'hotel','amount_cents':60000}}]}
                return {'ok':True,'stop_reason':'end_turn','content':[{'type':'text','text':'Over limit, cite kversion-a paragraph 1 / TEST-POLICY-v1.'}]}
            observed.append((op,key,value))
            if op=='knowledge.search':return {'ok':True,'result':{'matches':[{'version_id':'kversion-a','paragraph':1,'excerpt':'Hotel limit 500 CNY.'}]}}
            return {'ok':True,'result':{'policy_id':'TEST-POLICY','policy_version':'1','status':'OVER_LIMIT','limit_cents':50000}}
        def trusted(path):
            if path=='/workspace/capability_client.py':return {'call':call}
            if path=='/workspace/model_protocol_v2.py':return vars(contract)
            raise AssertionError('Unexpected guest file')
        output=io.StringIO()
        with patch('runpy.run_path',side_effect=trusted),patch.object(sys,'stdin',io.StringIO(json.dumps(context))),patch.object(sys,'stdout',output):
            source=(Path(__file__).resolve().parents[1]/'examples/standard_loop/agent.py').read_text()
            exec(compile(source,'<trusted-platform-loop>','exec'),{})
        self.assertEqual(observed,[('knowledge.search','hotel',None),('mcp_business.call','expense_check',{'category':'hotel','amount_cents':60000})])
        self.assertTrue(all(m['system']==system for m in model))
        self.assertTrue(all([t['name'] for t in m['tools']]==['knowledge_search','business_expense_check'] for m in model))
        self.assertIn('kversion-a',json.dumps(model[1]['messages'],ensure_ascii=False))
        self.assertEqual(json.loads(output.getvalue())['result']['tool_calls'],2)
