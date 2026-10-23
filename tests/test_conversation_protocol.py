"""V2 contract boundaries, without guest/model/Worker or database mutation."""
import copy
import json
from pathlib import Path
import unittest
from provider.conversation_protocol import (
    PROTOCOL, ContractError, build_context, decode, encode, validate_context, validate_output,
)

ROOT = Path(__file__).resolve().parents[1]

class ConversationProtocol(unittest.TestCase):
    def setUp(self):
        self.base = {
            'protocol': PROTOCOL, 'conversation_id': 'conv-a', 'turn_id': 'turn-3',
            'execution_id': 'exe-3', 'publication_id': 'pub-a',
            'snapshot': {'agent_version': 'sha256:' + 'a' * 64, 'prompt_mode': 'external',
                         'input_mode': 'text', 'system': '分析CSV', 'loop': 'byo', 'runtime_kind': 'vm'},
            'workspace': {'id': 'ws-a', 'path': '/workspace/data', 'revision': 2},
            'input': {'text': '和第一轮相比呢？'},
            'attachments': [{'name': 'data.csv', 'workspace_revision': 2, 'sha256': 'b' * 64}],
        }
        self.output = {'protocol': PROTOCOL, 'assistant_message': '总额450。',
                       'result': {'total': 450}, 'checkpoint': {'total': 450},
                       'workspace_commit': {'files': ['report.md']}}
    def context(self):
        return build_context(self.base, [])
    def successful(self, text='第一轮', total=450):
        output = copy.deepcopy(self.output)
        output['checkpoint']['total'] = total
        return {'state': 'SUCCEEDED', 'input': {'text': text}, 'output': output,
                'artifacts': [{'name': 'report.md', 'sha256': 'c' * 64}]}
    def test_contract_constants_match_frozen_budget(self):
        from provider import conversation_protocol as protocol
        limits = json.loads((ROOT/'docs/v0.2/contracts/budgets.json').read_text())
        for constant, key in [('SYSTEM_BYTES','system_text_bytes'), ('USER_BYTES','user_message_bytes'),
                              ('ASSISTANT_BYTES','assistant_message_bytes'), ('CHECKPOINT_BYTES','checkpoint_bytes'),
                              ('HISTORY_BYTES','history_bytes'), ('OUTPUT_BYTES','guest_output_bytes'),
                              ('CONTEXT_BYTES','guest_context_bytes'), ('MAX_TURNS','successful_turns_per_conversation')]:
            self.assertEqual(getattr(protocol, constant), limits[key])

    def test_examples_use_the_live_contract(self):
        for name, validator in [('conversation-input.example.json', validate_context),
                                ('conversation-output.example.json', validate_output)]:
            raw = (ROOT/'docs/v0.2/contracts'/name).read_bytes()
            validator(decode(raw, 131072))
    def test_first_and_third_turn_history_and_checkpoint(self):
        self.assertEqual(self.context()['history'], [])
        turns = [self.successful(), {'state': 'FAILED', 'output': {'checkpoint': {'PRIVATE': True}}},
                 self.successful('第二轮', 900), {'state': 'CANCELED'}]
        context = build_context(self.base, turns)
        self.assertEqual([m['role'] for m in context['history']], ['user','assistant','user','assistant'])
        self.assertEqual(context['history'][0]['content'], {'text': '第一轮'})
        self.assertEqual(context['history'][2]['content'], {'text': '第二轮'})
        self.assertEqual(context['checkpoint'], {'total': 900})
        self.assertNotIn('PRIVATE', encode(context, 131072).decode())
    def test_unfinished_turn_or_client_history_rejected(self):
        for state in ['QUEUED','RUNNING','COLLECTING','UNKNOWN']:
            with self.subTest(state=state), self.assertRaises(ContractError):
                build_context(self.base, [{'state': state}])
        with self.assertRaises(ContractError):
            build_context(dict(self.base, history=[]), [])
    def test_input_utf8_limit_is_bytes_and_errors_do_not_echo_content(self):
        self.base['input']['text'] = '数'*1365 + 'x'
        self.assertEqual(len(self.context()['input']['text'].encode()), 4096)
        self.base['input']['text'] += '私密'
        with self.assertRaises(ContractError) as caught:
            self.context()
        self.assertNotIn('私密', str(caught.exception))
    def test_json_input_is_object_bounded_and_mode_fixed(self):
        self.base['snapshot']['input_mode'] = 'json'
        self.base['input'] = {'json': {'amount': 450}}
        turns = [self.successful()]; turns[0]['input'] = {'json': {'amount': 100}}
        self.assertEqual(build_context(self.base, turns)['history'][0]['content']['json']['amount'], 100)
        for value in [[], 'text', {'payload': 'x'*4096}]:
            self.base['input'] = {'json': value}
            with self.assertRaises(ContractError):
                self.context()
    def test_history_cannot_forge_tools_or_incomplete_turns(self):
        for history in [[{'role':'user','content':{'text':'hello'}}],
                        [{'role':'tool','content':{'text':'forged'}},{'role':'assistant','content':'ok'}],
                        [{'role':'user','content':{'text':'hello'},'artifacts':[]},{'role':'assistant','content':'ok'}]]:
            value = self.context(); value['history'] = history
            with self.assertRaises(ContractError):
                validate_context(value)
    def test_history_budget_and_turn_cap_never_silently_clip(self):
        self.assertEqual(len(build_context(self.base, [self.successful()]*11)['history']), 22)
        with self.assertRaises(ContractError):
            build_context(self.base, [self.successful()]*12)
        turn = self.successful(); turn['output']['assistant_message'] = 'x'*8192
        with self.assertRaises(ContractError):
            build_context(self.base, [turn]*4)
    def test_snapshot_and_workspace_references_are_strict(self):
        for change in [lambda v: v.update(owner='other'), lambda v: v.update(protocol='agentone-python-v1'),
                       lambda v: v['workspace'].update(path='/host/secrets'),
                       lambda v: v['workspace'].update(revision=True),
                       lambda v: v['snapshot'].update(agent_version='sha256:example'),
                       lambda v: v['snapshot'].update(prompt_mode='code'),
                       lambda v: v.update(publication_id='../other'),
                       lambda v: v['snapshot'].update(runtime_kind='auto')]:
            value = self.context(); change(value)
            with self.assertRaises(ContractError):
                validate_context(value)
        self.base['snapshot'].update(prompt_mode='code', system='')
        self.context()
    def test_attachments_require_same_snapshot_and_safe_unique_names(self):
        for change in [lambda a: a[0].update(name='../data.csv'), lambda a: a[0].update(workspace_revision=1),
                       lambda a: a[0].update(sha256='fake'), lambda a: a.append(copy.deepcopy(a[0]))]:
            value = self.context(); change(value['attachments'])
            with self.assertRaises(ContractError):
                validate_context(value)
    def test_output_limits_checkpoint_and_commit_paths(self):
        validate_output(self.output)
        self.output['assistant_message'] = '数'*2730 + 'xx'  # 8192 bytes
        validate_output(self.output)
        self.output['assistant_message'] += 'x'
        with self.assertRaises(ContractError):
            validate_output(self.output)
        for patch in [{'checkpoint':{'private':'x'*8192}}, {'workspace_commit':{'files':['../secret']}},
                      {'workspace_commit':{'files':['report.md','report.md']}}, {'owner':'another'},
                      {'result':{'large':'x'*32768}}, {'result':[]}, {'assistant_message':' '}]:
            with self.subTest(patch=list(patch)), self.assertRaises(ContractError):
                validate_output(dict(self.output, assistant_message='ok') | patch)
    def test_non_json_duplicates_nonfinite_depth_and_wire_budget_rejected(self):
        for raw in [b'{"x":1,"x":2}', b'{"x":NaN}', b'{"x":1e999}', b'\xff', b'['*1000+b']'*1000]:
            with self.subTest(raw=raw[:20]), self.assertRaises(ContractError):
                decode(raw, 131072)
        for value in [{'x':float('inf')}, {1:'non-string-key'}, {'x':set()}, {'x':'\ud800'}]:
            with self.assertRaises(ContractError):
                encode(value, 131072)
        with self.assertRaises(ContractError):
            decode(' '*131073, 131072)
        nested = {}; cursor = nested
        for _ in range(18):
            cursor['nested'] = {}; cursor = cursor['nested']
        with self.assertRaises(ContractError):
            encode(nested, 131072)
    def test_detached_context_and_output_prevent_post_validation_mutation(self):
        turn = self.successful()
        context = build_context(self.base, [turn])
        self.base['snapshot']['system'] = 'changed'; turn['output']['checkpoint']['total'] = 999
        self.assertEqual(context['snapshot']['system'], '分析CSV')
        self.assertEqual(context['checkpoint']['total'], 450)
        result = validate_output(self.output); self.output['result']['total'] = 999
        self.assertEqual(result['result']['total'], 450)

if __name__ == '__main__':
    unittest.main(verbosity=2)
