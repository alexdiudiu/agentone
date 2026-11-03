"""Fixed read-only business tool contract; policies are selected by the operator."""
import hashlib,json,re

TOOL={'name':'expense_check','description':'Check an amount against the configured policy. This is evidence, not approval or payment.',
      'input_schema':{'type':'object','properties':{'category':{'type':'string','enum':['hotel','meal','taxi']},'amount_cents':{'type':'integer','minimum':0,'maximum':100000000}},'required':['category','amount_cents']}}

def policy(value):
    if type(value) is not dict or set(value)!={'policy_id','version','limits_cents'}:raise ValueError('Invalid operator business policy')
    if any(type(value[k]) is not str or not re.fullmatch(r'[A-Za-z0-9_.-]{1,64}',value[k]) for k in ('policy_id','version')):raise ValueError('Invalid business policy identity')
    limits=value['limits_cents']
    if type(limits) is not dict or set(limits)!={'hotel','meal','taxi'} or any(type(n) is not int or not 0<=n<=100000000 for n in limits.values()):raise ValueError('Invalid business policy limits')
    return value

def fingerprint(value):return hashlib.sha256(json.dumps(policy(value),sort_keys=True,separators=(',',':')).encode()).hexdigest()

def request(value):
    if type(value) is not dict or type(value.get('seq')) is not int or not 1<=value['seq']<=24:raise ValueError('Invalid business request')
    if value.get('op')=='mcp.list' and set(value)=={'seq','op'}:return value
    if set(value)!={'seq','op','tool','arguments'} or value['op']!='mcp.call' or value['tool']!='expense_check':raise ValueError('Invalid business tool')
    args=value['arguments']
    if type(args) is not dict or set(args)!={'category','amount_cents'} or args['category'] not in ('hotel','meal','taxi') or type(args['amount_cents']) is not int or not 0<=args['amount_cents']<=100000000:raise ValueError('Invalid business arguments')
    return value
