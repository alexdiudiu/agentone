#!/usr/bin/env python3
"""Provision a Batch B reference application against a running AgentOne.

Env:
  AGENTONE_BASE_URL       console/API base
  AGENTONE_OWNER_TOKEN    developer/admin token that owns the deployment
  AGENTONE_DEPLOYMENT_ID  existing ACTIVE deployment id
  AGENTONE_APP_NAME       optional, default batch-b-demo
  AGENTONE_APP_ENV_FILE   output env file, default ./customer-app.env (0600)

The application credential is written to the env file and never printed.
"""
import json
import os
import stat
import urllib.error
import urllib.request

BASE = os.environ.get('AGENTONE_BASE_URL', '').rstrip('/')
TOKEN = os.environ.get('AGENTONE_OWNER_TOKEN', '')
DEPLOYMENT = os.environ.get('AGENTONE_DEPLOYMENT_ID', '')
NAME = os.environ.get('AGENTONE_APP_NAME', 'batch-b-demo')
OUT = os.environ.get('AGENTONE_APP_ENV_FILE', 'customer-app.env')


def api(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={'Content-Type': 'application/json',
                                          'Authorization': 'Bearer ' + TOKEN})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read() or b'{}')
    except urllib.error.HTTPError as exc:
        raise SystemExit('HTTP %s %s: %s' % (exc.code, path,
                                             exc.read(1000).decode(errors='replace')))


def main():
    if not BASE or not TOKEN or not DEPLOYMENT:
        raise SystemExit('AGENTONE_BASE_URL, AGENTONE_OWNER_TOKEN and '
                         'AGENTONE_DEPLOYMENT_ID are required')
    app = api('POST', '/api/applications', {'name': NAME})
    cred = api('POST', '/api/applications/%s/credentials' % app['id'],
               {'label': 'reference-backend'})
    api('POST', '/api/applications/%s/deployments' % app['id'],
        {'deployment_id': DEPLOYMENT})
    lines = [
        'AGENTONE_BASE_URL=%s' % BASE,
        'AGENTONE_APP_ID=%s' % app['id'],
        'AGENTONE_APP_TOKEN=%s' % cred['token'],
        'AGENTONE_DEPLOYMENT_ID=%s' % DEPLOYMENT,
    ]
    with open(OUT, 'w') as fh:
        fh.write('\n'.join(lines) + '\n')
    os.chmod(OUT, stat.S_IRUSR | stat.S_IWUSR)
    print('application_id=%s credential_id=%s env=%s (token not printed)'
          % (app['id'], cred['id'], OUT))


if __name__ == '__main__':
    main()
