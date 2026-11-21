"""VM VPC identity: static address pool, deterministic MAC, netplan config."""
import base64
import ipaddress
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agentone import runtime
from agentone.vpc import container_range, vm_address_pool


def test_pools_are_disjoint_and_inside_the_subnet():
    cidr = "10.64.0.0/24"
    start, end = container_range(cidr)
    pool = vm_address_pool(cidr)
    c_net = list(ipaddress.ip_network(cidr).hosts())
    c_ips = c_net[c_net.index(ipaddress.ip_address(start)):
                  c_net.index(ipaddress.ip_address(end)) + 1]
    assert not set(map(str, c_ips)) & set(pool)
    assert pool[0] == "10.64.0.128" and pool[-1] == "10.64.0.249"


def test_vm_mac_is_stable_unicast_and_agent_specific():
    first = runtime.vpc_mac("agent-a")
    assert first == runtime.vpc_mac("agent-a")
    assert first != runtime.vpc_mac("agent-b")
    octets = [int(x, 16) for x in first.split(":")]
    assert len(octets) == 6
    assert octets[0] & 0x01 == 0, "must be unicast"
    assert octets[0] & 0x02, "must be locally administered"


def test_vm_netplan_matches_mac_and_static_address():
    cfg = runtime.vm_netplan("52:54:00:12:34:56", "10.64.0.130", "10.64.0.0/24")
    assert 'macaddress: "52:54:00:12:34:56"' in cfg
    assert 'addresses: ["10.64.0.130/24"]' in cfg
    assert "dhcp4: false" in cfg


def test_vm_user_data_configures_vpc_before_running_command():
    data = runtime.vm_user_data(
        "vm-a", "echo hi",
        vpc={"mac": "52:54:00:12:34:56", "ip": "10.64.0.130",
             "cidr": "10.64.0.0/24"})
    assert "netplan apply" in data
    # netplan file travels base64-encoded and must be applied before the command
    start = data.index("netplan apply")
    assert data.index("AGENTONE_EXIT") > start
    blob = data.split("echo '", 1)[1].split("'", 1)[0]
    netplan = base64.b64decode(blob).decode()
    assert "10.64.0.130/24" in netplan
    assert 'macaddress: "52:54:00:12:34:56"' in netplan


def test_vm_without_vpc_has_no_netplan_step():
    data = runtime.vm_user_data("vm-b", "echo hi")
    assert "netplan" not in data


def test_vm_nad_has_no_ipam():
    from agentone.network_controller import vm_nad_config
    import json
    cfg = json.loads(vm_nad_config("vpcid", 200))
    assert cfg["bridge"] == "br-vpc-200"
    assert cfg["ipam"] == {}
    assert cfg["name"] == "vpc-vpcid-l2"


def test_container_nad_uses_low_half_of_subnet():
    from agentone.network_controller import nad_config
    import json
    cfg = json.loads(nad_config("vpcid", 200, "10.64.0.0/24", "10.64.0.1"))
    assert cfg["ipam"]["range_start"] == "10.64.0.10"
    assert cfg["ipam"]["range_end"] == "10.64.0.127"
