"""Join approved nodes using SSH-captured credentials; never print join secrets."""
import argparse
import json
import shlex
import subprocess

parser = argparse.ArgumentParser()
parser.add_argument('suffix', choices=['12', '14', '15'])
args = parser.parse_args()
names = {'12': 'ebn0002', '14': 'ebn0003', '15': 'hci0001'}


def ssh(suffix, command, **kwargs):
    return subprocess.run(['ssh', '-S', '/tmp/agentone-ssh-' + suffix,
                           'root@172.16.3.' + suffix, command], check=True, **kwargs)


joined = ssh('11', 'cat /root/agentone-cluster-private/worker-join-command',
             stdout=subprocess.PIPE).stdout.decode()
argv = shlex.split(joined)
token = argv[argv.index('--token') + 1]
ca_hash = argv[argv.index('--discovery-token-ca-cert-hash') + 1]
config = {'apiVersion': 'kubeadm.k8s.io/v1beta4', 'kind': 'JoinConfiguration',
          'discovery': {'bootstrapToken': {'apiServerEndpoint': '172.16.3.16:6443',
                                          'token': token, 'caCertHashes': [ca_hash]}},
          'nodeRegistration': {'name': names[args.suffix],
                               'criSocket': 'unix:///run/containerd/containerd.sock',
                               'kubeletExtraArgs': [{'name': 'node-ip', 'value': '172.16.3.' + args.suffix}]}}
if args.suffix != '15':
    # Capture all upload output in memory so certificateKey never enters tool logs.
    result = ssh('11', 'kubeadm init phase upload-certs --upload-certs', stdout=subprocess.PIPE).stdout.decode()
    key = result.strip().splitlines()[-1].strip()
    assert len(key) == 64 and all(c in '0123456789abcdef' for c in key)
    config['controlPlane'] = {'localAPIEndpoint': {'advertiseAddress': '172.16.3.' + args.suffix,
                                                  'bindPort': 6443}, 'certificateKey': key}
command = ('set -eu\numask 077\nmkdir -p /root/agentone-cluster-private\n'
           'cat > /root/agentone-cluster-private/join.json\n'
           'kubeadm join --config /root/agentone-cluster-private/join.json '
           '> /root/agentone-cluster-private/kubeadm-join.log 2>&1\n'
           'printf "JOIN_SUCCEEDED\\n"')
ssh(args.suffix, command, input=json.dumps(config).encode())
print(names[args.suffix], 'joined')
