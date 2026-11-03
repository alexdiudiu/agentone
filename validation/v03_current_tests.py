import json,time,unittest
from pathlib import Path
root=Path(__file__).resolve().parents[1]
modules=json.loads((root/'evidence/v03/v34b2-tests.json').read_text())['modules']+['tests.test_runtime_assets','tests.test_memory_forget','tests.test_long_memory_standard','tests.test_runtime_configuration','tests.test_agent_availability','tests.test_capability_services']
t=time.monotonic();result=unittest.TextTestRunner(verbosity=1).run(unittest.defaultTestLoader.loadTestsFromNames(modules))
report={'modules':modules,'tests':result.testsRun,'passed':result.wasSuccessful() and not result.skipped,'failures':len(result.failures),'errors':len(result.errors),'skipped':len(result.skipped),'elapsed_seconds':round(time.monotonic()-t,2)}
(root/'evidence/v03/v34c-tests.json').write_text(json.dumps(report,indent=2)+'\n')
print(json.dumps(report));raise SystemExit(not report['passed'])
