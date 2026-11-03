"""Bounded v2 wire contract. No execution, credentials, persistence or v1 changes."""
import json
import re

PROTOCOL = 'agentone-conversation-v2'
SYSTEM_BYTES = USER_BYTES = 4096
ASSISTANT_BYTES = CHECKPOINT_BYTES = 8192
HISTORY_BYTES = OUTPUT_BYTES = 32768
CONTEXT_BYTES = 131072
MAX_TURNS = 12
MAX_DEPTH = 16

class ContractError(ValueError):
    """Public, value-free validation reason; never contains input content."""

def fail(reason):
    raise ContractError(reason)

def _tree(value, depth=0):
    if depth > MAX_DEPTH:
        fail('JSON nesting exceeds limit')
    if type(value) is dict:
        for key, item in value.items():
            if type(key) is not str:
                fail('JSON keys must be strings')
            _tree(item, depth + 1)
    elif type(value) is list:
        for item in value:
            _tree(item, depth + 1)
    elif value is not None and type(value) not in (str, int, float, bool):
        fail('Value is not JSON')

def encode(value, limit):
    _tree(value)
    try:
        raw = json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf-8')
    except (ValueError, UnicodeError, OverflowError):
        fail('Invalid JSON value')
    if len(raw) > limit:
        fail('JSON byte limit exceeded')
    return raw

def _pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            fail('Duplicate JSON key')
        result[key] = value
    return result

def decode(raw, limit):
    if type(raw) not in (str, bytes):
        fail('JSON document required')
    try:
        if len(raw.encode('utf-8') if type(raw) is str else raw) > limit:
            fail('JSON byte limit exceeded')
        value = json.loads(raw, object_pairs_hook=_pairs,
                           parse_constant=lambda _: fail('Non-finite JSON number'))
    except (UnicodeError, json.JSONDecodeError, RecursionError, ValueError) as error:
        if isinstance(error, ContractError):
            raise
        fail('Invalid JSON document')
    encode(value, limit)
    return value

def fields(value, required, optional=()):
    if type(value) is not dict or set(value) - set(required) - set(optional) or set(required) - set(value):
        fail('Invalid contract fields')

def text(value, limit, *, empty=False):
    if type(value) is not str or (not empty and not value.strip()) or '\0' in value:
        fail('Invalid text')
    try:
        size = len(value.encode('utf-8'))
    except UnicodeError:
        fail('Invalid text encoding')
    if size > limit:
        fail('Text byte limit exceeded')

def reference(value):
    if type(value) is not str or not re.fullmatch(r'[A-Za-z0-9_-]{1,80}', value):
        fail('Invalid resource reference')

def digest(value):
    if type(value) is not str or not re.fullmatch(r'[a-f0-9]{64}', value):
        fail('Invalid SHA256')

def filename(value):
    if type(value) is not str or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,63}', value) or '..' in value:
        fail('Invalid workspace filename')

def revision(value):
    if type(value) is not int or not 0 <= value <= 2147483647:
        fail('Invalid revision')

def input_value(value, mode):
    if mode == 'text':
        fields(value, ('text',))
        text(value['text'], USER_BYTES)
    elif mode == 'json':
        fields(value, ('json',))
        if type(value['json']) is not dict:
            fail('JSON input must be an object')
        encode(value['json'], USER_BYTES)
    else:
        fail('Invalid input mode')

def artifacts(value):
    if type(value) is not list or len(value) > 64:
        fail('Invalid artifact references')
    names = set()
    for item in value:
        fields(item, ('name', 'sha256'))
        filename(item['name']); digest(item['sha256'])
        if item['name'] in names:
            fail('Duplicate artifact name')
        names.add(item['name'])

def validate_context(value):
    """Validate a trusted server-built context and return a detached JSON copy."""
    raw = encode(value, CONTEXT_BYTES)
    fields(value, ('protocol', 'conversation_id', 'turn_id', 'execution_id', 'publication_id',
                   'snapshot', 'workspace', 'input', 'history', 'attachments', 'checkpoint'), ('capabilities', 'dependencies', 'harness'))
    if value['protocol'] != PROTOCOL:
        fail('Unsupported conversation protocol')
    for key in ('conversation_id', 'turn_id', 'execution_id', 'publication_id'):
        reference(value[key])
    snapshot = value['snapshot']
    fields(snapshot, ('agent_version', 'prompt_mode', 'input_mode', 'system', 'loop', 'runtime_kind'))
    if type(snapshot['agent_version']) is not str or not snapshot['agent_version'].startswith('sha256:'):
        fail('Invalid agent version')
    digest(snapshot['agent_version'][7:])
    if snapshot['prompt_mode'] not in ('code', 'external') or snapshot['loop'] not in ('byo', 'standard') or snapshot['runtime_kind'] not in ('vm', 'microvm', 'container'):
        fail('Invalid publication snapshot')
    text(snapshot['system'], SYSTEM_BYTES, empty=True)
    if snapshot['prompt_mode'] == 'code' and snapshot['system']:
        fail('Code prompt mode cannot contain external instructions')
    input_value(value['input'], snapshot['input_mode'])
    workspace = value['workspace']
    fields(workspace, ('id', 'path', 'revision'))
    reference(workspace['id']); revision(workspace['revision'])
    if workspace['path'] != '/workspace/data':
        fail('Invalid guest workspace path')
    history = value['history']
    if type(history) is not list or len(history) % 2 or len(history) >= MAX_TURNS * 2:
        fail('History must contain complete successful turns below turn limit')
    encode(history, HISTORY_BYTES)
    for index, message in enumerate(history):
        fields(message, ('role', 'content'), ('artifacts',) if index % 2 else ())
        if message['role'] != ('assistant' if index % 2 else 'user'):
            fail('Invalid history role order')
        if index % 2:
            text(message['content'], ASSISTANT_BYTES)
            artifacts(message.get('artifacts', []))
        else:
            input_value(message['content'], snapshot['input_mode'])
    attachments = value['attachments']
    if type(attachments) is not list or len(attachments) > 16:
        fail('Invalid attachments')
    names = set()
    for item in attachments:
        fields(item, ('name', 'workspace_revision', 'sha256'))
        filename(item['name']); revision(item['workspace_revision']); digest(item['sha256'])
        if item['workspace_revision'] != workspace['revision'] or item['name'] in names:
            fail('Attachment snapshot mismatch')
        names.add(item['name'])
    checkpoint = value['checkpoint']
    if checkpoint is not None:
        if type(checkpoint) is not dict:
            fail('Checkpoint must be an object')
        encode(checkpoint, CHECKPOINT_BYTES)
    if 'capabilities' in value:
        capabilities = value['capabilities']
        fields(capabilities, (), ('memory', 'mcp', 'model','browser','code_execution','mcp_remote','memory_longterm','knowledge','mcp_business'))
        for kind, description in capabilities.items():
            fields(description, ('client_path', 'operations', 'max_calls') if kind in ('memory','browser','code_execution','mcp_remote','memory_longterm','knowledge','mcp_business') else ('client_path',))
            if description['client_path'] != '/workspace/capability_client.py':
                fail('Invalid guest capability client path')
            if kind in ('memory','browser','code_execution','mcp_remote','memory_longterm','knowledge','mcp_business'):
                operations = description['operations']
                if type(operations) is not list or not operations or any(type(op) is not str for op in operations) or len(operations) != len(set(operations)) or not set(operations) <= ({'get', 'put', 'delete'} if kind in ('memory','memory_longterm') else {'navigate','extract'} if kind=='browser' else {'execute'} if kind=='code_execution' else {'search'} if kind=='knowledge' else {'expense_check'} if kind=='mcp_business' else {'runtime_info','workspace_rules'}):
                    fail('Invalid memory operations')
                if type(description['max_calls']) is not int or description['max_calls'] not in (16, 24):
                    fail('Invalid capability call budget')
    if 'dependencies' in value:
        dependency = value['dependencies']
        fields(dependency, ('dependency_profile', 'dependency_sha256', 'model_mode'))
        if dependency['dependency_profile'] != 'langgraph-v1' or dependency['model_mode'] not in ('deterministic_stub', 'real_model'):
            fail('Invalid dependency declaration')
        digest(dependency['dependency_sha256'])
    if 'harness' in value:
        harness=value['harness']
        fields(harness,('binding_sha256','allowed_tools','workspace_operations'))
        if type(harness['binding_sha256']) is not str or not harness['binding_sha256'].startswith('sha256:'):fail('Invalid Harness binding digest')
        digest(harness['binding_sha256'][7:])
        for key,allowed in [('allowed_tools',{'runtime_info','summarize_csv','read_file','write_file','memory_get','memory_put','long_memory_get','long_memory_put','long_memory_delete','browser_navigate','browser_extract','code_execute','remote_runtime_info','remote_workspace_rules','knowledge_search','business_expense_check'}),('workspace_operations',{'read_file','write_file','summarize_csv'})]:
            names=harness[key]
            if type(names) is not list or len(names)>len(allowed) or any(type(n) is not str or n not in allowed for n in names) or len(names)!=len(set(names)):fail('Invalid Harness tools')
    return json.loads(raw)

def validate_output(value):
    raw = encode(value, OUTPUT_BYTES)
    fields(value, ('protocol', 'assistant_message', 'result'), ('workspace_commit', 'checkpoint'))
    if value['protocol'] != PROTOCOL:
        fail('Unsupported conversation protocol')
    text(value['assistant_message'], ASSISTANT_BYTES)
    if type(value['result']) is not dict:
        fail('Result must be an object')
    if 'workspace_commit' in value:
        fields(value['workspace_commit'], ('files',))
        files = value['workspace_commit']['files']
        if type(files) is not list or len(files) > 64:
            fail('Invalid workspace commit')
        for name in files:
            filename(name)
        if len(set(files)) != len(files):
            fail('Duplicate committed filename')
    if value.get('checkpoint') is not None:
        if type(value['checkpoint']) is not dict:
            fail('Checkpoint must be an object')
        encode(value['checkpoint'], CHECKPOINT_BYTES)
    return json.loads(raw)

def build_context(base, completed_turns):
    """Caller must supply owner-scoped, ordered records from ONE conversation.

    Pending turns are rejected; failed/canceled inputs and checkpoints stay out of
    successful history. No clipping and no implicit execution or state commit.
    """
    if type(base) is not dict or 'history' in base or 'checkpoint' in base:
        fail('History and checkpoint are server-derived')
    history, checkpoint = [], None
    for turn in completed_turns:
        if turn.get('state') in ('FAILED', 'CANCELED'):
            continue
        if turn.get('state') != 'SUCCEEDED':
            fail('Conversation has an unfinished turn')
        if len(history) >= (MAX_TURNS - 1) * 2:
            fail('Successful turn limit reached; start a new conversation')
        output = validate_output(turn['output'])
        history.extend([{'role': 'user', 'content': turn['input']},
                        {'role': 'assistant', 'content': output['assistant_message'],
                         'artifacts': turn.get('artifacts', [])}])
        checkpoint = output.get('checkpoint')
    return validate_context(dict(base, history=history, checkpoint=checkpoint))
