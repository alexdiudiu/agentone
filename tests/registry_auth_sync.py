"""Operator-only sync of registry basic-auth accounts and TLS material.

Reads ACTIVE registry accounts from the preview database and applies them to a
Kubernetes Secret used by the registry's htpasswd auth, then restarts the
registry so it reloads the file. This touches the shared cluster: it is never
run by tests and requires an explicit --confirm-apply plus cluster permission.

Usage (on the control node, inside or beside the preview API):
  python3 registry_auth_sync.py render --out /tmp/htpasswd
  python3 registry_auth_sync.py apply --confirm-apply
  python3 registry_auth_sync.py tls --dir /root/agentone-registry-auth
"""
import argparse
import os
import subprocess
import sys
import tempfile

from agentone import config, images
from provider.task_ledger import Ledger

NAMESPACE = "agentone-registry"
SECRET = "registry-auth"
TLS_SECRET = "registry-tls"
DEPLOYMENT = "agentone-registry"


def _kubectl(*args, stdin=None):
    return subprocess.run(["kubectl", *args], input=stdin, text=True,
                          capture_output=True, check=True).stdout


def render(out):
    ledger = Ledger(config.DB_DSN)
    assert ledger.current_database() == "agentone_preview"
    body = images.ImageStore(ledger).render_htpasswd()
    with open(out, "w") as target:
        target.write(body)
    os.chmod(out, 0o600)
    print("wrote %d account lines" % (body.count("\n")))


def apply(confirm):
    if confirm != "agentone-registry":
        raise SystemExit("pass --confirm-apply agentone-registry")
    ledger = Ledger(config.DB_DSN)
    assert ledger.current_database() == "agentone_preview"
    body = images.ImageStore(ledger).render_htpasswd()
    with tempfile.NamedTemporaryFile("w", delete=False) as handle:
        handle.write(body)
        path = handle.name
    try:
        manifest = _kubectl("-n", NAMESPACE, "create", "secret", "generic",
                            SECRET, "--from-file=htpasswd=" + path,
                            "--dry-run=client", "-o", "yaml")
        _kubectl("apply", "-f", "-", stdin=manifest)
        _kubectl("-n", NAMESPACE, "rollout", "restart", "deploy/" + DEPLOYMENT)
        print("applied %d accounts" % body.count("\n"))
    finally:
        os.unlink(path)


def tls(directory):
    os.makedirs(directory, mode=0o700, exist_ok=True)
    cert = os.path.join(directory, "tls.crt")
    key = os.path.join(directory, "tls.key")
    if not (os.path.exists(cert) and os.path.exists(key)):
        subprocess.run([
            "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
            "-days", "3650", "-keyout", key, "-out", cert,
            "-subj", "/CN=agentone-registry",
            "-addext",
            "subjectAltName=DNS:agentone-registry.agentone-registry.svc,"
            "DNS:agentone-registry.agentone-registry.svc.cluster.local"],
            check=True)
        os.chmod(key, 0o600)
    manifest = _kubectl("-n", NAMESPACE, "create", "secret", "tls", TLS_SECRET,
                        "--cert=" + cert, "--key=" + key,
                        "--dry-run=client", "-o", "yaml")
    _kubectl("apply", "-f", "-", stdin=manifest)
    print("tls secret applied; mount /certs and set REGISTRY_HTTP_TLS_*")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("render", "apply", "tls"))
    parser.add_argument("--out", default="/tmp/registry-htpasswd")
    parser.add_argument("--dir", default="/root/agentone-registry-auth")
    parser.add_argument("--confirm-apply", nargs="?", const="", default="")
    args = parser.parse_args()
    if args.mode == "render":
        render(args.out)
    elif args.mode == "apply":
        apply(args.confirm_apply)
    else:
        tls(args.dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
