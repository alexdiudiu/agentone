"""Read-only deployment contract: both control services see live trust directory."""
import json,subprocess
for name in ('api','worker'):
 container='agentone-provider-lab-'+name+'-1'
 info=json.loads(subprocess.check_output(['docker','inspect',container]))[0]
 mounts={x['Destination']:x for x in info['Mounts']}
 assert '/run/container-trust' in mounts and not mounts['/run/container-trust']['RW'],name
 assert mounts['/run/container-trust']['Source']=='/etc/agent-one-lab/container-trust'
 value=subprocess.check_output(['docker','exec',container,'python','-c','from provider.container_trust import catalog; print(len(catalog()))']).decode().strip()
 assert int(value)>=1,name
 if name=='api':assert '/run/secrets/model.json' not in mounts
 print(name,'policy-read-only-visible',value)
