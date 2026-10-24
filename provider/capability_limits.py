"""Select immutable limits from persisted execution identity, never guest fields."""
from dataclasses import dataclass
import json
from .conversation_protocol import PROTOCOL

@dataclass(frozen=True)
class Limits:
    version: int
    request: int
    response: int
    calls: int
    models: int

V1 = Limits(1, 4096, 4096, 16, 4)
V2 = Limits(2, 65536, 16384, 24, 6)

def limits(store, eid):
    rows = store.query('SELECT request_json FROM infra_executions WHERE id=?', (eid,))
    if not rows:
        raise ValueError('Unknown execution')
    request = json.loads(rows[0]['request_json'])
    protocol = request.get('_agent', {}).get('protocol')
    if protocol == PROTOCOL:
        marker = request.get('_conversation', {})
        valid = store.query('SELECT 1 FROM conversation_turns WHERE id=? AND conversation_id=? AND execution_id=?',
                            (marker.get('turn_id'), marker.get('conversation_id'), eid))
        if not valid:
            raise ValueError('V2 capability execution binding missing')
        return V2
    if protocol == 'agentone-python-v1':
        return V1
    raise ValueError('Unsupported capability protocol')
