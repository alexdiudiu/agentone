"""The unified egress contract: every runtime is told to use the allow-listing
proxy, and non-runtime traffic is explicitly bypassed."""
import base64
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agentone import config, runtime


def test_proxy_env_sets_both_cases_and_no_proxy():
    env = runtime._proxy_env()
    assert env["HTTP_PROXY"] == env["http_proxy"] == config.EGRESS_PROXY
    assert env["HTTPS_PROXY"] == env["https_proxy"] == config.EGRESS_PROXY
    assert env["NO_PROXY"] == env["no_proxy"] == config.EGRESS_NO_PROXY
    for internal in (".svc", "10.96.0.0/12", "172.16.3.0/24"):
        assert internal in env["NO_PROXY"]


def test_microvm_uses_node_nodeport_not_cluster_ip():
    env = runtime._proxy_env(microvm=True)
    assert env["HTTP_PROXY"] == config.EGRESS_PROXY_MICROVM
    assert ":31280" in env["HTTP_PROXY"]
    assert ".svc" not in env["HTTP_PROXY"]


def test_no_proxy_keeps_cluster_and_management_off_the_proxy():
    # The proxy is for internet egress only; cluster and node traffic must
    # never be routed through it or internal calls would depend on an add-on.
    for cidr in ("10.244.0.0/16", "10.64.0.0/12", "172.16.3.0/24"):
        assert cidr in config.EGRESS_NO_PROXY


def test_vm_cloud_init_exports_proxy_and_runs_command():
    data = runtime.vm_user_data("vm-a", "wget -qO- https://pypi.org/simple/")
    assert "export " in data
    assert "HTTP_PROXY='%s'" % config.EGRESS_PROXY in data
    assert "NO_PROXY='%s'" % config.EGRESS_NO_PROXY in data
    assert "AGENTONE_EXIT" in data
    # completion marker goes to the serial console after the disk write, so
    # the adapter can stop the VM instead of sleeping a fixed budget
    assert runtime.VM_CONSOLE_DONE in data
    assert "> /dev/console" in data
    # the command travels base64-encoded, so quoting in it cannot break YAML
    encoded = base64.b64encode(
        b"wget -qO- https://pypi.org/simple/").decode()
    assert encoded in data
