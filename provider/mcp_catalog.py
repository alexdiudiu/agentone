"""Operator-owned public read-only catalog. No user endpoints/commands."""
import hashlib,json
SERVER_ID='runtime-docs-v1'
TOOLS={
 'runtime_info':{'description':'Read public configured sandbox specifications.','parameters':{'kind':['vm','microvm','container']}},
 'workspace_rules':{'description':'Read public Workspace limits.','parameters':{}},
}
CATALOG_SHA256=hashlib.sha256(json.dumps({'server_id':SERVER_ID,'tools':TOOLS},sort_keys=True,separators=(',',':')).encode()).hexdigest()


def arguments(tool,args):
    if tool not in TOOLS or not isinstance(args,dict):raise ValueError('Unknown tool or invalid arguments')
    if tool=='runtime_info':
        if set(args)!={'kind'} or args['kind'] not in ('vm','microvm','container'):raise ValueError('Invalid runtime kind')
    elif args:raise ValueError('Tool takes no arguments')
    return args
