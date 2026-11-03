"""Ship candidate source only; private migration copies/logs stay on the server."""
import base64
import argparse
import hashlib
import io
import json
from pathlib import Path
import subprocess
import zipfile

root = Path(__file__).resolve().parents[1]
parser=argparse.ArgumentParser();parser.add_argument('--harness',action='store_true');parser.add_argument('--harness-native',action='store_true');parser.add_argument('--harness-model-only',action='store_true');parser.add_argument('--browser-agent',action='store_true');parser.add_argument('--browser-cleanup',action='store_true');parser.add_argument('--browser-composite',action='store_true');parser.add_argument('--browser-public-agent',action='store_true');parser.add_argument('--browser-security',action='store_true');parser.add_argument('--browser-policy-agent',action='store_true');parser.add_argument('--browser-standard',action='store_true');parser.add_argument('--recovery-check',action='store_true');parser.add_argument('--code-agent',action='store_true');parser.add_argument('--remote-mcp-agent',action='store_true');parser.add_argument('--combined-standard',action='store_true');parser.add_argument('--combined-faults',action='store_true');parser.add_argument('--long-memory-agent',action='store_true');args=parser.parse_args()
if args.long_memory_agent and any(vars(args)[k] for k in vars(args) if k!='long_memory_agent'):parser.error('Long-term Memory mode cannot combine modes or mount models')
if args.combined_faults and any(vars(args)[k] for k in vars(args) if k!='combined_faults'):parser.error('Combined faults cannot mount models or combine modes')
if args.combined_standard and any(vars(args)[k] for k in vars(args) if k!='combined_standard'):parser.error('Combined standard runs as a separate bounded mode')
if args.recovery_check and any([args.harness,args.harness_native,args.harness_model_only,args.browser_agent,args.browser_cleanup,args.browser_composite,args.code_agent,args.remote_mcp_agent]):parser.error('Recovery check runs only fixed workloads without models')
if args.browser_standard:args.browser_policy_agent=True
if args.browser_policy_agent:args.browser_public_agent=True
if args.browser_cleanup or args.browser_public_agent:args.browser_agent=True
if args.browser_security:args.browser_composite=True
files = [p for base in ['provider', 'vm_broker'] for p in (root / base).glob('*') if p.is_file() and p.suffix in {'.py', '.json', '.lock'}]
files += [root / name for name in ['deploy/v03/rehearse_final.py', 'validation/v03_candidate_runtime.py', 'validation/v03_candidate_migration.py']]
if args.combined_standard or args.browser_standard or args.harness or args.harness_native or args.harness_model_only:
    files += [root/'validation/v03_candidate_harness.py',root/'examples/standard_loop/agent.py']
if args.browser_agent or args.browser_composite:
    files += [root/name for name in ['validation/v03_candidate_standard_browser.py' if args.browser_standard else 'validation/v03_candidate_browser_security.py' if args.browser_security else 'validation/v03_candidate_composite.py' if args.browser_composite else 'validation/v03_candidate_browser_agent.py','deploy/v03/browser.apparmor','deploy/v03/browser-seccomp.json']]
if args.combined_standard:files.extend([root/name for name in ['validation/v03_candidate_final.py','validation/v03_remote_mcp_fixture.py','deploy/v03/browser.apparmor','deploy/v03/browser-seccomp.json']])
if args.combined_faults:files.extend([root/name for name in ['validation/v03_candidate_combined_faults.py','validation/v03_remote_mcp_fixture.py','deploy/v03/browser.apparmor','deploy/v03/browser-seccomp.json']])
if args.remote_mcp_agent:files.extend([root/'validation/v03_candidate_remote_agent.py',root/'validation/v03_remote_mcp_fixture.py'])
if args.long_memory_agent:files.append(root/'validation/v03_candidate_final_memory.py')
if args.code_agent:files.append(root/'validation/v03_candidate_code_agent.py')
files += [p for p in (root / 'validation/p0/workload').iterdir() if p.is_file()]
buffer = io.BytesIO()
source_sha256={}
with zipfile.ZipFile(buffer, 'w') as archive:
    for file in files:
        name=str(file.relative_to(root));raw=file.read_bytes()
        archive.writestr(name,raw)
        source_sha256[name]=hashlib.sha256(raw).hexdigest()
encoded = base64.b64encode(buffer.getvalue()).decode()
script = '''import base64,io,os,runpy,sys,tempfile,zipfile
os.umask(0o077)
folder=tempfile.mkdtemp(prefix='agentone-v03-candidate-')
zipfile.ZipFile(io.BytesIO(base64.b64decode(%r))).extractall(folder)
# Only source files are mounted into the non-root candidate, never credentials.
os.chmod(folder,0o755)
for directory,names,files in os.walk(folder):
 os.chmod(directory,0o755)
 for name in files:os.chmod(os.path.join(directory,name),0o644)
sys.path.insert(0,folder)
sys.argv=['rehearse.py']+%r
runpy.run_path(folder+'/deploy/v03/rehearse_final.py',run_name='__main__')
''' % (encoded,['--long-memory-agent'] if args.long_memory_agent else ['--combined-faults'] if args.combined_faults else ['--combined-standard'] if args.combined_standard else ['--remote-mcp-agent'] if args.remote_mcp_agent else ['--code-agent'] if args.code_agent else ['--browser-standard'] if args.browser_standard else ['--browser-policy-agent'] if args.browser_policy_agent else ['--browser-security'] if args.browser_security else ['--browser-public-agent'] if args.browser_public_agent else ['--browser-composite'] if args.browser_composite else ['--browser-agent'] if args.browser_agent else ['--harness-native'] if args.harness_native else ['--harness-model-only'] if args.harness_model_only else ['--harness'] if args.harness else [])
compile(script, '<candidate-rehearsal-remote>', 'exec')
result = subprocess.run(['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8', 'root@192.168.12.215', 'python3 -'],
                        input=script, capture_output=True, text=True, timeout=1400)
if result.returncode:
    raise SystemExit('Candidate transport/orchestration failed: ' + str(result.returncode))
report = json.loads(result.stdout)
report['source_sha256'] = source_sha256
target = root / ('evidence/v03/v36-byo-memory-rehearsal.json' if args.long_memory_agent else 'evidence/v03/v33-combined-fault-rehearsal.json' if args.combined_faults else 'evidence/v03/v36-final-rehearsal.json' if args.combined_standard else 'evidence/v03/v33c3b-remote-agent-rehearsal.json' if args.remote_mcp_agent else 'evidence/v03/v33c2-code-agent-rehearsal.json' if args.code_agent else 'evidence/v03/v33b2b2c2-standard-rehearsal.json' if args.browser_standard else 'evidence/v03/v33b2b2c1-policy-agent-rehearsal.json' if args.browser_policy_agent else 'evidence/v03/v33b2b2b2-security-rehearsal.json' if args.browser_security else 'evidence/v03/v33b2b2b2-public-agent-rehearsal.json' if args.browser_public_agent else 'evidence/v03/v33b2b2b1-composite-rehearsal.json' if args.browser_composite else 'evidence/v03/v33-recovery-runtime-rehearsal.json' if args.recovery_check else 'evidence/v03/v33b2b1-cleanup-rehearsal.json' if args.browser_cleanup else 'evidence/v03/v33b2a-agent-rehearsal.json' if args.browser_agent else 'evidence/v03/v32b-native-rehearsal.json' if args.harness_native else 'evidence/v03/v32b-model-rehearsal.json' if args.harness_model_only else 'evidence/v03/v32b-rehearsal.json' if args.harness else 'evidence/v03/v31b3-rehearsal.json')
target.write_text(json.dumps(report, indent=2) + '\n')
print(json.dumps({k: v for k, v in report.items() if k != 'source_sha256'}, indent=2))
raise SystemExit(not report.get('passed'))
