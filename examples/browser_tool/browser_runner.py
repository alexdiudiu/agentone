#!/usr/bin/env python3
"""Fixed Chromium/Playwright image runner for AgentOne Batch B WP3.

The platform supplies the target and action through environment variables.
This runner validates the target again, runs headless Chromium with a bounded
timeout, writes any download artifacts under BROWSER_DOWNLOAD_DIR, and prints
one JSON object on stdout.  It never accepts arbitrary Chromium flags.
"""
import base64
import glob
import hashlib
import html
import json
import os
import re
import signal
import subprocess
import sys
import time
from urllib.parse import urlsplit

URL = os.environ.get('BROWSER_URL', '')
ACTION = os.environ.get('BROWSER_ACTION', 'inspect')
ALLOW = [x.strip().lower().lstrip('.') for x in
         os.environ.get('BROWSER_ALLOW', '').split(',') if x.strip()]
NO_PROXY = [x.strip().lower() for x in
            os.environ.get('BROWSER_NO_PROXY', '').split(',') if x.strip()]
TIMEOUT = max(5, min(120, int(os.environ.get('BROWSER_TIMEOUT', '45'))))
DOWNLOAD_DIR = os.environ.get('BROWSER_DOWNLOAD_DIR', '/tmp/downloads')
MAX_DOWNLOAD = int(os.environ.get('BROWSER_MAX_DOWNLOAD_BYTES', str(5 * 1024 * 1024)))
MAX_TEXT = int(os.environ.get('BROWSER_MAX_TEXT_BYTES', '8000'))
VIEWPORT = os.environ.get('BROWSER_VIEWPORT', '640,480')
CHROME = os.environ.get('BROWSER_CHROMIUM') or (
    glob.glob('/ms-playwright/chromium-*/chrome-linux/chrome') or [''])[0]


def fail(message, code='browser_failed'):
    print(json.dumps({'ok': False, 'error': message, 'code': code},
                     ensure_ascii=False))
    raise SystemExit(1)


def host_allowed(host):
    for item in ALLOW:
        if host == item or host.endswith('.' + item):
            return True
    return False


def direct(host):
    for item in NO_PROXY:
        if item.startswith('.'):
            if host == item[1:] or host.endswith(item):
                return True
        elif host == item:
            return True
    return False


def validate():
    if not URL or not URL.isascii() or any(ord(c) < 33 or ord(c) == 127 for c in URL):
        fail('url must be printable ASCII', 'invalid_url')
    try:
        parts = urlsplit(URL)
        port = parts.port
    except ValueError:
        fail('invalid url', 'invalid_url')
    if parts.scheme not in ('http', 'https'):
        fail('only http/https is supported', 'invalid_url')
    if parts.username or parts.password or not parts.hostname:
        fail('url must not contain credentials', 'invalid_url')
    if port not in (None, 80, 443):
        fail('only ports 80/443 are supported', 'invalid_url')
    host = parts.hostname.lower().rstrip('.')
    if not host_allowed(host):
        fail('target not allowed', 'target_not_allowed')
    if ACTION not in ('inspect', 'screenshot', 'pdf'):
        fail('action=inspect|screenshot|pdf', 'invalid_action')
    if not CHROME or not os.path.exists(CHROME):
        fail('chromium binary missing', 'image_invalid')
    return host


def browser_version():
    try:
        out = subprocess.run([CHROME, '--version'], capture_output=True,
                             text=True, timeout=10)
        return (out.stdout or out.stderr).strip()[:120]
    except Exception:
        return ''


def extract(dom):
    title = ''
    match = re.search(r'<title[^>]*>(.*?)</title>', dom, re.S | re.I)
    if match:
        title = html.unescape(re.sub(r'\s+', ' ', match.group(1))).strip()[:300]
    text = re.sub(r'<(script|style|noscript)[^>]*>.*?</\1>', ' ', dom,
                  flags=re.S | re.I)
    text = re.sub(r'<!--.*?-->', ' ', text, flags=re.S)
    text = html.unescape(re.sub(r'<[^>]+>', ' ', text))
    text = re.sub(r'\s+', ' ', text).strip()
    return title, text[:MAX_TEXT]


def main():
    host = validate()
    os.makedirs(DOWNLOAD_DIR, exist_ok=True)
    for old in glob.glob(os.path.join(DOWNLOAD_DIR, '*')):
        try:
            os.unlink(old)
        except OSError:
            pass
    proxy = (os.environ.get('BROWSER_PROXY') or
             os.environ.get('HTTPS_PROXY') or os.environ.get('HTTP_PROXY') or '')
    args = [
        CHROME, '--headless=new', '--no-sandbox', '--disable-gpu',
        '--disable-dev-shm-usage', '--hide-scrollbars', '--no-first-run',
        '--no-default-browser-check', '--disable-background-networking',
        '--disable-sync', '--disable-extensions', '--disable-default-apps',
        '--metrics-recording-only', '--safebrowsing-disable-auto-update',
        '--user-data-dir=/tmp/chrome-profile', '--crash-dumps-dir=/tmp/crashes',
        '--window-size=' + VIEWPORT, '--virtual-time-budget=5000',
    ]
    if proxy and not direct(host):
        args.append('--proxy-server=' + proxy)
        bypass = ['<-loopback>'] + [x[1:] if x.startswith('.') else x
                                    for x in NO_PROXY if x]
        if bypass:
            args.append('--proxy-bypass-list=' + ';'.join(bypass))
    out_path = ''
    if ACTION == 'screenshot':
        out_path = os.path.join(DOWNLOAD_DIR, 'page.png')
        args.append('--screenshot=' + out_path)
    elif ACTION == 'pdf':
        out_path = os.path.join(DOWNLOAD_DIR, 'page.pdf')
        args.append('--print-to-pdf=' + out_path)
    else:
        args.append('--dump-dom')
    args.append(URL)

    started = time.time()
    proc = subprocess.Popen(args, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True,
                            start_new_session=True)
    try:
        stdout, stderr = proc.communicate(timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except Exception:
            proc.kill()
        stdout, stderr = proc.communicate()
        fail('browser timed out after %ss' % TIMEOUT, 'timeout')
    result = {
        'ok': proc.returncode == 0,
        'action': ACTION,
        'url': URL,
        'host': host,
        'chromium': browser_version(),
        'elapsed_ms': int((time.time() - started) * 1000),
        'downloads': [],
        'stderr_tail': (stderr or '')[-500:],
    }
    if ACTION == 'inspect':
        title, text = extract(stdout or '')
        result.update({'title': title, 'text': text, 'bytes': len(stdout or '')})
    else:
        if not out_path or not os.path.exists(out_path):
            result['ok'] = False
            result['error'] = 'browser did not write %s' % ACTION
        else:
            raw = open(out_path, 'rb').read()
            digest = hashlib.sha256(raw).hexdigest()
            item = {'name': os.path.basename(out_path), 'bytes': len(raw),
                    'sha256': digest}
            if len(raw) <= 30000:
                item['content_b64'] = base64.b64encode(raw).decode()
            if len(raw) > MAX_DOWNLOAD:
                result['ok'] = False
                result['error'] = 'download exceeds limit'
            result['downloads'].append(item)
        result['title'] = ''
    if not result['ok'] and 'error' not in result:
        result['error'] = 'chromium exited %s' % proc.returncode
    encoded = base64.b64encode(
        json.dumps(result, ensure_ascii=False).encode()).decode()
    # The log pipeline treats JSON-looking lines as structured and renders
    # them back as Python repr; a base64 envelope keeps the result verbatim.
    print('AGENTONE_BROWSER_RESULT:' + encoded)
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception as exc:
        fail('%s: %s' % (type(exc).__name__, str(exc)[:300]))
