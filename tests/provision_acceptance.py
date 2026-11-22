#!/usr/bin/env python3
"""Provision the v32 user-acceptance kit. Tokens are written only to 0600 files."""
import argparse
import json
import os
import stat
import time
import urllib.error
import urllib.request

CSV = "name,amount\nA,10\nB,20\nC,30\n"
KNOWLEDGE = ("退款政策：普通退款需要主管审批。\n\n"
             "VIP 退款需要客户成功经理和财务共同审批。\n\n"
             "本文件是验收知识，不是生产政策。")
SKILL = "使用准确事实；引用知识时给出标题和段落；不要编造数字。"
SLOW = ("import time\n"
        "def execute(context, call):\n"
        "    time.sleep(180)\n"
        "    return {'assistant_message': 'slow done', 'result': {'slow': True}, "
        "'workspace_commit': {'files': []}, 'checkpoint': {}}\n")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--base', default='http://172.16.3.14:30088')
    ap.add_argument('--admin-token-file', required=True)
    ap.add_argument('--out-dir', default='/root/agentone-acceptance/2026-11-22')
    args = ap.parse_args()
    base = args.base.rstrip('/')
    admin = open(args.admin_token_file).read().strip()
    os.makedirs(args.out_dir, exist_ok=True)
    os.umask(0o077)

    def api(method, path, body=None, token=admin):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(base + path, data=data, method=method,
                                     headers={'Content-Type': 'application/json',
                                              'Authorization': 'Bearer ' + token})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                raw = r.read()
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            raise RuntimeError('%s %s -> %s %s' % (method, path, exc.code,
                                                   exc.read(500).decode(errors='replace')))

    record = {'base': base, 'created_at': time.strftime('%Y-%m-%dT%H:%M:%S'),
              'developers': {}, 'fixtures': {}}
    for key in ('a', 'b'):
        username = 'accept-dev-%s-%d' % (key, int(time.time()))
        user = api('POST', '/api/admin/users', {'username': username, 'role': 'user'})
        token = user['token']
        skill = api('POST', '/api/skills', {'name': '验收技能-' + key,
                                           'content': SKILL}, token)
        skill_version = api('POST', '/api/skills/%s/publish' % skill['id'], {}, token)
        knowledge = api('POST', '/api/knowledge', {'title': '验收退款知识-' + key,
                                                  'content': KNOWLEDGE}, token)
        agent = api('POST', '/api/agents', {'name': '验收智能体-' + key,
                                           'runtime_kind': 'container', 'spec': {}}, token)
        api('POST', '/api/agents/%s/draft' % agent['id'], {
            'mode': 'configured', 'runtime_kind': 'container',
            'system_prompt': '你是验收助手。使用工具和知识回答；无法回答时明确说不知道。',
            'source': '',
            'capabilities': {
                'memory': {'session': True, 'long_term': True},
                'skill_version_ids': [skill_version['id']],
                'knowledge_version_ids': [knowledge['version_id']],
                'mcp': {'service': 'runtime-docs-v1', 'tools': ['runtime_info']},
                'tools': {'code': False, 'browser': False},
            }}, token)
        version = api('POST', '/api/agents/%s/versions' % agent['id'], {}, token)
        publication = api('POST', '/api/agents/%s/publications' % agent['id'],
                          {'version_id': version['id']}, token)
        deployment = api('POST', '/api/agents/%s/deployments' % agent['id'],
                         {'publication_id': publication['id'],
                          'name': '验收服务-' + key}, token)
        application = api('POST', '/api/applications',
                          {'name': '验收应用-' + key}, token)
        credential = api('POST', '/api/applications/%s/credentials' %
                         application['id'], {'label': 'acceptance'}, token)
        api('POST', '/api/applications/%s/deployments' % application['id'],
            {'deployment_id': deployment['id']}, token)
        record['developers'][key] = {
            'username': username, 'token': token,
            'agent_id': agent['id'], 'version_id': version['id'],
            'deployment_id': deployment['id'],
            'application_id': application['id'],
            'app_credential': credential['token'],
            'knowledge_id': knowledge['id'], 'knowledge_version_id': knowledge['version_id'],
            'skill_version_id': skill_version['id'],
        }
    # dev A also gets a slow BYO fixture for T09
    a = record['developers']['a']
    slow_agent = api('POST', '/api/agents', {'name': '验收慢任务',
                                            'runtime_kind': 'container', 'spec': {}},
                     a['token'])
    api('POST', '/api/agents/%s/draft' % slow_agent['id'], {
        'mode': 'byo', 'runtime_kind': 'container', 'source': SLOW}, a['token'])
    slow_version = api('POST', '/api/agents/%s/versions' % slow_agent['id'], {}, a['token'])
    slow_pub = api('POST', '/api/agents/%s/publications' % slow_agent['id'],
                   {'version_id': slow_version['id']}, a['token'])
    slow_dep = api('POST', '/api/agents/%s/deployments' % slow_agent['id'],
                   {'publication_id': slow_pub['id'], 'name': '验收慢服务'}, a['token'])
    a['slow_deployment_id'] = slow_dep['id']
    # allowed BYO image fixture (container only)
    image_agent = api('POST', '/api/agents', {'name': '验收 BYO 镜像',
                                             'runtime_kind': 'container', 'spec': {}},
                      a['token'])
    api('POST', '/api/agents/%s/draft' % image_agent['id'], {
        'mode': 'byo_image', 'runtime_kind': 'container',
        'image_ref': 'docker.io/agentone/byo-image-agent:wp3-v2',
        'image_digest': 'sha256:d448ae9e7d70a37148155e4b4ba7088e03a9350bb338a1e04e3145f8cc163454',
        'system_prompt': ''}, a['token'])
    image_version = api('POST', '/api/agents/%s/versions' % image_agent['id'], {}, a['token'])
    record['fixtures'] = {'csv': 'data.csv', 'knowledge': '退款政策', 'skill': '验收技能',
                          'slow_agent': slow_agent['id'],
                          'byo_image_version': image_version['id'],
                          'byo_image': 'docker.io/agentone/byo-image-agent:wp3-v2'}

    private = os.path.join(args.out_dir, 'accounts.json')
    with open(private, 'w') as fh:
        json.dump(record, fh, ensure_ascii=False, indent=2)
    os.chmod(private, stat.S_IRUSR | stat.S_IWUSR)
    # private reference-server env files
    for key in ('a', 'b'):
        d = record['developers'][key]
        env = ('AGENTONE_BASE_URL=%s\nAGENTONE_APP_ID=%s\nAGENTONE_APP_TOKEN=%s\n'
               'AGENTONE_DEPLOYMENT_ID=%s\n' % (base, d['application_id'],
                                                d['app_credential'], d['deployment_id']))
        path = os.path.join(args.out_dir, 'reference-%s.env' % key)
        with open(path, 'w') as fh:
            fh.write(env)
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    with open(os.path.join(args.out_dir, 'data.csv'), 'w') as fh:
        fh.write(CSV)
    with open(os.path.join(args.out_dir, 'knowledge.md'), 'w') as fh:
        fh.write(KNOWLEDGE)
    print(json.dumps({'ok': True, 'out_dir': args.out_dir,
                      'developers': list(record['developers']),
                      'fixtures': record['fixtures']}, ensure_ascii=False))


if __name__ == '__main__':
    main()
