import argparse,json,time,unittest
from pathlib import Path
root=Path(__file__).resolve().parents[1]
parser=argparse.ArgumentParser();parser.add_argument('--report',default='v46-engineering-tests.json');args=parser.parse_args()
if Path(args.report).name!=args.report or not args.report.endswith('.json'):parser.error('report must be a JSON filename')
modules=json.loads((root/'evidence/v03/v34c-tests.json').read_text())['modules']+['tests.test_harness_definitions','tests.test_harness_definitions_bff','tests.test_deployments','tests.test_deployments_bff','tests.test_runtime_relations','tests.test_runtime_relations_bff','tests.test_skills','tests.test_skill_bindings','tests.test_skills_bff','tests.test_knowledge','tests.test_knowledge_bff','tests.test_business_mcp','tests.test_resource_standard','tests.test_memory_resource_reference']
t=time.monotonic();result=unittest.TextTestRunner(verbosity=1).run(unittest.defaultTestLoader.loadTestsFromNames(modules))
report={'modules':modules,'tests':result.testsRun,'passed':result.wasSuccessful() and not result.skipped,'failures':len(result.failures),'errors':len(result.errors),'skipped':len(result.skipped),'elapsed_seconds':round(time.monotonic()-t,2),'scope':'v0.4 local core; production stays v0.3/schema18'}
(root/'evidence/v04'/args.report).write_text(json.dumps(report,indent=2)+'\n');print(json.dumps(report));raise SystemExit(not report['passed'])
