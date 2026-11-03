"""Real browser-only candidate; no model, main Agent, or production DB access."""
import json
import sys

from provider.browser_adapter import BrowserAdapter, PROFILE, sandbox_verified


def main():
    mode, execution_id = sys.argv[1:3]
    adapter=BrowserAdapter('/tmp/agentone-browser-proof')
    row={'id':'caplease-'+execution_id,'execution_id':execution_id,'instance_name':'aone-cap-'+execution_id,
         'purpose':'browser','runtime_kind':'container','template':PROFILE}
    if mode=='recover':
        row.update(json.loads(sys.argv[3]))
        print(json.dumps({'cleanup':adapter.reconcile_and_destroy(row)}));return
    receipt=None
    try:
        receipt=adapter.create(row)
        row.update(receipt)
        if mode=='leave':
            print(json.dumps({'resource':row,'left_running_for_separate_process_recovery':True}));return
        inspection=adapter.command(row,'inspect')
        sandbox=inspection['sandbox_page']
        arguments=inspection['version_page']
        sandbox_ok=sandbox_verified(inspection)
        adapter.command(row,'navigate_fixture')
        result=adapter.command(row,'extract_fixture')
        assert result['text']=='BROWSER_JS_TOTAL=42' and result['url']=='http://127.0.0.1:18080/catalog'
        denied=ownership=False
        try:adapter.command(row,'http://example.com/')
        except ValueError:denied=True
        try:adapter.owned(row|{'id':'foreign-lease'})
        except ValueError:ownership=True
        instance=adapter.owned(row);instance.reload();host=instance.attrs['HostConfig']
        evidence={'browser_version':inspection['version'],'sandbox_page':sandbox,
                  'no_sandbox_argument_absent':'--no-sandbox' not in arguments,
                  'sandbox_verified':sandbox_ok,'dynamic_dom':result,'arbitrary_operation_rejected':denied,
                  'foreign_lease_rejected':ownership,'container':{'network':host['NetworkMode'],
                  'read_only':host['ReadonlyRootfs'],'user':instance.attrs['Config']['User'],
                  'bind_mounts':len(host.get('Binds') or []),'published_ports':bool(host.get('PortBindings')),
                  'cpu':host['NanoCpus']/1e9,'memory_mb':host['Memory']//1024**2,'pids_limit':host['PidsLimit'],
                  'cap_drop':host['CapDrop'],'security_opt':[x if not x.startswith('seccomp=') else 'seccomp=fixed-default-deny-profile' for x in host['SecurityOpt']]}}
        evidence['passed']=sandbox_ok and denied and ownership and host['NetworkMode']=='none' and host['ReadonlyRootfs'] and not host.get('Binds') and not host.get('PortBindings')
    finally:
        if mode!='leave' or receipt is None:
            cleanup=adapter.reconcile_and_destroy(row)
    evidence['cleanup']=cleanup
    evidence['passed']=evidence['passed'] and all(cleanup.values())
    print(json.dumps(evidence))


if __name__=='__main__':main()
