> 历史单机运行参考：阶段编号与当前集群 P1–P3 不同。当前入口见 [平台部署](phase1/README.md) 与 [集群索引](../docs/cluster/README.md)，勿直接套用旧宿主命令。

# P3 小规格 VM 运行与恢复

VM 固定为 1 vCPU、768 MiB、4 GiB qcow2 overlay，无网卡，无宿主目录挂载。Ubuntu 24.04 Minimal 基础镜像只读，来宾 Agent 以 UID 1000 经 virtio-serial 接收可信 Worker 的固定任务。API 不开放来宾执行接口。

## 服务与目录

- Provider：`agentone-provider-lab.service`；服务器本地 `127.0.0.1:18100`。
- VM Broker：`agentone-vm-broker.service`；`/run/agentone-vm/broker.sock`，root:10001、0660；API 容器没有此挂载。
- 虚拟化：`libvirtd.service`，`qemu:///system`；默认网络保持 inactive，不为任务启动 NAT。
- 基础镜像：`/var/lib/libvirt/images/agentone/base/ubuntu-24.04-minimal-cloudimg-amd64.img`。
- 每次执行：`/var/lib/libvirt/images/agentone/instances/<lease-id>/`，包含 overlay、seed、XML、控制 socket 与控制台日志。
- 持久数据和身份仍在 `/var/lib/agent-one-lab`、`/etc/agent-one-lab/users.json`；身份和数据库不进入验收证据。

## 安装与验证

服务器需安装 `qemu-system-x86 qemu-utils libvirt-daemon-system libvirt-clients cloud-image-utils ovmf ubuntu-cloudimage-keyring`。从 Ubuntu 官方 Minimal noble release 下载镜像、SHA256SUMS 和 SHA256SUMS.gpg，放入上述 base 目录；执行以下脚本前必须核对代码内固化的镜像摘要。

```sh
cd /opt/agent-one-lab
bash deploy/p3/install-broker.sh
bash deploy/p1/install.sh
PROVIDER_VM_TESTS=1 PYTHONPATH=. python3 -m unittest discover -s tests -p test_vm_remote.py
PYTHONPATH=. python3 validation/p3_acceptance.py
```

显式使用 `/usr/share/OVMF/OVMF_CODE_4M.fd`，避免本机自动固件选择不兼容。SMBIOS 标记 `ds=nocloud`，让 cloud-init 检测本地 seed；模板屏蔽网络 wait-online 与 Snap 初始化等待，适应无网卡运行。控制通道复用连接并校验 request_id；执行请求不因连接失败而自动重放。

## 对账与回退

```sh
systemctl status agentone-provider-lab agentone-vm-broker
virsh -c qemu:///system list --all
journalctl -u agentone-vm-broker -n 60 --no-pager
```

Broker 只管理带本平台 namespace metadata 且 lease/execution 匹配的 VM。对账时同时确认数据库租约、libvirt domain 和每租约目录。清理失败会保留租约占用，由 Worker 后续重试。不要先手工删除磁盘或覆盖数据库。

P2 部署环境保存在服务器 `deploy/p1/.env.p2-baseline`；升级前 SQLite 在线备份在 `backups/provider-pre-p3.sqlite3`，仅 root 可读。回退前停止新任务准入，等待或取消现有任务，确认 VM/MicroVM/Container 任务租约全部 RELEASED、VM domain 和 overlay 目录为空，再停止 Provider，将 `.env.p2-baseline` 复制为 `.env` 并按 compose 原配置启动。无 schema 迁移，一般无需恢复旧数据库；直接恢复旧备份会丢失 P3 之后的记录，须单独评估。

Broker 可以保留为 inactive 以便排查；不要修改 CubeSandbox 服务、基础模板、路由或旧项目归档。P4 继续验证自动选择、故障注入和容量异常；此阶段并发固定 1。
