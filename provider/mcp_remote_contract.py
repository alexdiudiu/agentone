"""Public immutable remote reference catalog; no endpoints or credentials."""
import hashlib
import json
from urllib.parse import urlsplit

CONNECTION_ID='runtime-docs-http-v1'
SERVER_NAME='agentone-runtime-docs-http'
SCHEMAS={
    'runtime_info':{'type':'object','properties':{'kind':{'type':'string','enum':['vm','microvm','container']}},'required':['kind']},
    'workspace_rules':{'type':'object','properties':{}},
}

def without_titles(value):
    if isinstance(value,dict):return {k:without_titles(v) for k,v in value.items() if k!='title'}
    if isinstance(value,list):return [without_titles(v) for v in value]
    return value

CATALOG_SHA256=hashlib.sha256(json.dumps(SCHEMAS,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def endpoint(url,allow_loopback_http=False):
    if type(url) is not str or len(url)>2048 or not url.isascii() or any(ord(c)<=32 or ord(c)==127 for c in url) or '\\' in url:
        raise ValueError('Invalid fixed MCP endpoint')
    parsed=urlsplit(url)
    if parsed.username is not None or parsed.password is not None or parsed.query or parsed.fragment or not parsed.hostname or not parsed.path or parsed.port==0:
        raise ValueError('Invalid fixed MCP endpoint')
    if parsed.scheme!='https' and not (allow_loopback_http is True and parsed.scheme=='http' and parsed.hostname=='127.0.0.1'):
        raise ValueError('Remote MCP requires verified HTTPS')
    return url


def request(value):
    if type(value) is not dict or type(value.get('seq')) is not int or not 1<=value['seq']<=24:
        raise ValueError('Invalid remote MCP request')
    op=value.get('op')
    if op=='mcp.list' and set(value)=={'seq','op'}:return value
    if op!='mcp.call' or set(value)!={'seq','op','tool','arguments'} or type(value['tool']) is not str or value['tool'] not in SCHEMAS or type(value['arguments']) is not dict:
        raise ValueError('Invalid remote MCP tool request')
    args=value['arguments']
    if value['tool']=='runtime_info':
        if set(args)!={'kind'} or args['kind'] not in ('vm','microvm','container'):raise ValueError('Invalid remote runtime kind')
    elif args:raise ValueError('Remote tool takes no arguments')
    return value
