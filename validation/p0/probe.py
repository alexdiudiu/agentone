#!/usr/bin/env python3
"""P0 只读体检与受控 Container 实测；不修改现有服务/软件包。"""
import argparse
import hashlib
import json
import platform
import shutil
import subprocess
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

IMAGE = (
    "docker.m.daocloud.io/library/python@sha256:"
    "646fb0bca3dd3ea1bcc6feb72c17ed16eed6e10cffc732fcc1478bd3e7f02d7b"
)


def command(args, timeout=20, check=False):
    proc = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    result = {"command": args, "exit_code": proc.returncode,
              "stdout": proc.stdout.strip(), "stderr": proc.stderr.strip()}
    if check and proc.returncode:
        raise RuntimeError(json.dumps(result, ensure_ascii=False))
    return result


def inventory():
    checks = {
        "cpu": ["nproc"], "memory": ["free", "-m"],
        "disk": ["df", "-h", "/", "/data/cubelet"],
        "mount": ["findmnt", "/data/cubelet"],
        "routes": ["ip", "-4", "route"],
        "docker": ["docker", "version", "--format", "{{.Server.Version}}"],
        "compose": ["docker", "compose", "version"],
        "cube_version": ["cubemastercli", "version"],
        "cube_templates": ["cubemastercli", "tpl", "list"],
        "cube_health": ["/usr/local/services/cubetoolbox/scripts/one-click/quickcheck.sh"],
        "vm_packages": ["dpkg-query", "-W", "qemu-system-x86", "libvirt-daemon-system", "cloud-image-utils"],
        "services": ["systemctl", "list-units", "cube-sandbox*", "--no-pager", "--plain", "--full"],
        "listeners": ["ss", "-lnt"],
    }
    result = {}
    for name, args in checks.items():
        try:
            result[name] = command(args, timeout=90 if name == "cube_health" else 20)
        except (OSError, subprocess.TimeoutExpired) as error:
            result[name] = {"error": str(error)}
    return {"utc_time": datetime.now(timezone.utc).isoformat(),
            "host": platform.node(), "kernel": platform.release(),
            "python": platform.python_version(), "kvm_present": Path("/dev/kvm").exists(),
            "vm_tools": {name: shutil.which(name) for name in ("virsh", "qemu-system-x86_64", "cloud-localds")},
            "checks": result}


def container_probe(evidence):
    name = "agentone-p0-" + uuid.uuid4().hex[:12]
    workload = Path(__file__).parent / "workload"
    command(["docker", "image", "inspect", IMAGE], check=True)
    result = {"container_name": name, "image": IMAGE, "state": "STARTED"}
    started = time.monotonic()
    try:
        created = command([
            "docker", "create", "--name", name,
            "--label", "agentone.managed=true", "--label", "agentone.stage=p0",
            "--network", "none", "--read-only", "--user", "65532:65532",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true",
            "--memory", "512m", "--memory-swap", "512m", "--cpus", "1",
            "--pids-limit", "64", "--tmpfs", "/workspace:rw,nosuid,nodev,size=16m,mode=1777",
            "--tmpfs", "/tmp:rw,nosuid,nodev,noexec,size=16m,mode=1777",
            "--workdir", "/workspace", IMAGE, "sleep", "120",
        ], check=True)
        result["instance_id"] = created["stdout"]
        command(["docker", "start", name], check=True)
        result["create_start_ms"] = round((time.monotonic() - started) * 1000, 2)
        for filename in ("analyze.py", "input.csv"):
            # Docker 29 拒绝 docker cp 写入只读根文件系统；通过来宾进程写 tmpfs。
            code = "from pathlib import Path; Path({!r}).write_bytes(bytes.fromhex({!r}))".format(
                f"/workspace/{filename}", (workload / filename).read_bytes().hex())
            command(["docker", "exec", name, "python", "-I", "-c", code], check=True)
        result["execution"] = command(["docker", "exec", name, "python", "-I", "-B", "/workspace/analyze.py"], check=True)
        result["isolation"] = command(["docker", "exec", name, "python", "-I", "-c",
            "import os,socket,json; print(json.dumps({'uid':os.getuid(),'interfaces':socket.if_nameindex()}))"], check=True)
        isolation = json.loads(result["isolation"]["stdout"])
        assert isolation["uid"] == 65532, isolation
        assert [x[1] for x in isolation["interfaces"]] == ["lo"], isolation
        output = evidence / "container-artifacts"
        output.mkdir(parents=True, exist_ok=True)
        for filename in ("summary.json", "report.md"):
            code = "import sys; f=open({!r},'rb'); sys.stdout.buffer.write(f.read(65537))".format(f"/workspace/{filename}")
            copied = command(["docker", "exec", name, "python", "-I", "-c", code], check=True)
            assert len(copied["stdout"].encode()) <= 65536, "Artifact too large"
            (output / filename).write_text(copied["stdout"] + "\n", encoding="utf-8")
        actual = json.loads((output / "summary.json").read_text())
        expected = json.loads((workload / "expected.json").read_text())
        assert actual == expected, {"actual": actual, "expected": expected}
        result["artifacts"] = {
            path.name: {"size": path.stat().st_size, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
            for path in output.iterdir()
        }
        result["state"] = "PASSED"
    except Exception as error:
        result["state"] = "FAILED"
        result["error"] = str(error)
    finally:
        # 仅销毁本次随机名称的验证容器，不执行全局清理。
        result["cleanup"] = command(["docker", "rm", "-f", name])
        observed = command(["docker", "ps", "-a", "--filter", f"name=^{name}$", "--format", "{{.ID}}"])
        result["cleanup_verified"] = observed["exit_code"] == 0 and not observed["stdout"]
        if not result["cleanup_verified"]:
            result["state"] = "FAILED"
        result["total_ms"] = round((time.monotonic() - started) * 1000, 2)
        (evidence / "container-probe.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--container", action="store_true", help="创建一个有界、无网络的 P0 验证容器，完成后销毁")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    baseline = inventory()
    (args.output / "baseline.json").write_text(json.dumps(baseline, ensure_ascii=False, indent=2) + "\n")
    if args.container:
        checked = container_probe(args.output)
        print(json.dumps(checked, ensure_ascii=False, indent=2))
        raise SystemExit(0 if checked["state"] == "PASSED" else 1)
    print("Inventory written:", args.output / "baseline.json")
