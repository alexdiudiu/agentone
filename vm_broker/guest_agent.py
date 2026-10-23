#!/usr/bin/env python3
"""NoCloud 注入的离线来宾控制服务；只通过 virtio 串口接收可信控制器请求。"""
import base64
import json
import os
import platform
import socket
import subprocess
import time

PORT = "/dev/virtio-ports/org.agentone.control"
LIMIT = 2 * 1024 * 1024


def handle(request):
    if request.get("op") == "ping":
        with open("/proc/meminfo") as source:
            memory = next(line for line in source if line.startswith("MemTotal:"))
        return {"kernel": platform.release(), "cpu": os.cpu_count(),
                "memory_kb": int(memory.split()[1]), "uid": os.getuid(),
                "interfaces": socket.if_nameindex()}
    if request.get("op") != "exec":
        raise ValueError("Unknown guest operation")
    args = request.get("args", [])
    if not args or args[0] not in {"python", "python3", "/usr/bin/python3"}:
        raise ValueError("Only controlled Python commands are supported")
    process = subprocess.run(["/usr/bin/python3", *args[1:]], stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=12,
                             cwd="/workspace")
    if len(process.stdout) > 800000:
        raise ValueError("Guest command output exceeds limit")
    return {"exit_code": process.returncode, "output": base64.b64encode(process.stdout).decode()}


def main():
    os.umask(0o077)
    while True:
        try:
            with open(PORT, "r+b", buffering=0) as channel:
                while True:
                    line = channel.readline(LIMIT + 1)
                    if not line:
                        break
                    try:
                        if len(line) > LIMIT or not line.endswith(b"\n"):
                            raise ValueError("Request too large")
                        request = json.loads(line)
                        result = {"ok": True, "result": handle(request), "request_id": request.get("request_id")}
                    except Exception as error:
                        result = {"ok": False, "error": type(error).__name__, "request_id": locals().get("request", {}).get("request_id")}
                    data = (json.dumps(result, separators=(",", ":")) + "\n").encode()
                    while data:
                        written = channel.write(data)
                        if not written:
                            raise OSError("Guest channel disconnected")
                        data = data[written:]
        except (OSError, ValueError):
            time.sleep(0.2)


if __name__ == "__main__":
    main()
