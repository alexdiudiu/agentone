# P3 交接文档（给 Codex）

日期：2026-11-20
状态：P1、P2 已交付；P3 进行中（规划、账本、Multus、Whereabouts、二层验证已完成，自动化与接入未完成）。
配套文档：`部署执行记录.md`、`Phase1-交付报告.md`、`Phase2-交付报告.md`、`Phase3-进展报告.md`、`网络架构与安全策略-定稿.md`。

## 1. 集群与节点

| 节点 | 带外 | 管理 IP | 存储 IP | 角色 |
| --- | --- | --- | --- | --- |
| ecm0001 | 192.16.4.10 | 172.16.3.10 | 10.34.3.10 | 暂停维护，未纳入本轮 |
| ebn0001 | 192.16.4.11 | 172.16.3.11 | 10.34.3.11 | control-plane + worker + OSD |
| ebn0002 | 192.16.4.12 | 172.16.3.12 | 10.34.3.12 | control-plane + worker + OSD |
| ecm0002 | 192.16.4.13 | 172.16.3.13 | 10.34.3.13 | 旧控制节点，未改动 |
| ebn0003 | 192.16.4.14 | 172.16.3.14 | 10.34.3.14 | control-plane + worker + OSD |
| hci0001 | 192.16.4.15 | 172.16.3.15 | 10.34.3.15 | worker + OSD |

- OS：CULinux Enterprise Edition 3.0（内核 5.10），NetworkManager + ifcfg-rh 后端；老节点 ecm0002 为 CentOS 7。
- bond：`bond_mgmt`（eno1，172.16.3.0/24，GW 172.16.3.254，802.3ad/layer3+4，单成员）；`bond_virt`（eno2，trunk，无 IP）。
- 存储网：`bond_mgmt.160`（VLAN 160，10.34.3.0/24，无网关）。
- SSH：root，凭据由用户线下提供；**不要写入仓库或日志**。

## 2. 集群网络规划（已实测确认）

| 网络 | 网段/VLAN | 网关 | 说明 |
| --- | --- | --- | --- |
| 带外 | 192.16.4.0/24 | — | 各节点 BMC |
| 管理 | 172.16.3.0/24 | 172.16.3.254 | K8s、平台、VIP 172.16.3.16 |
| 存储 | 10.34.3.0/24，VLAN 160 | 无 | Ceph public/cluster、RGW |
| 外部网络 | 192.168.3.0/24，**VLAN 199** | **192.168.3.254** | 交换机承载网关；实测 `.1` 无设备 |
| 用户 VPC | VLAN **200–1000**（`bond_virt` trunk） | 规划 `.1`（L3 未实现） | 每 VPC 独占一个 VLAN + 10.64.0.0/12 中一个 /24 |
| Pod | 10.244.0.0/16 | — | Calico VXLAN |
| Service | 10.96.0.0/16 | — | ClusterIP |
| Cube sandbox | 10.240.0.0/16 | — | `cube-dev` 挂在 bond_mgmt |

**VLAN 实测**：`bond_virt` 可用 199–1000；198 及以下、1001 及以上不通。VLAN 199 保留给外部网络；VPC 账本分配范围 200–1000。**注意**：此前的“每端口允许列表不一致”结论是测试方法造成的假象（同主机多 VLAN 共 /24），已更正。

## 3. 软件栈（已部署版本）

| 组件 | 版本 | 说明 |
| --- | --- | --- |
| Kubernetes | v1.32.13 | kubeadm，3 control + 4 worker（hci0001 为纯 worker） |
| Calico | v3.30.3 | VXLAN，Pod 10.244/16 |
| kube-vip | v0.8.9 | API VIP 172.16.3.16 |
| Ceph | 20.2.5（cephadm） | FSID `14c719f4-e3fd-11f1-afe4-1866da56f35a`；3 MON / 2 MGR / 12 OSD / MDS / 2 RGW |
| Ceph CSI | 3.15.1 | `ceph-csi` namespace；RBD + CephFS；nodeplugin metrics 18080 |
| CubeSandbox | 0.7.3，Helm revision 11 | `cube-system`；proxy NodePort 30080/30443/30090；cube CIDR 10.240/16 |
| KubeVirt | v1.5.3 | 四节点 virt-handler 4/4 |
| CDI | v1.61.5 | DataVolume 导入 |
| Multus | v4.1.0 thick | 四节点 4/4；bridge 等插件在 `/opt/cni/bin` |
| Whereabouts | v0.8.0 | 四节点 4/4；IPPool + OverlappingRange CRD |
| PostgreSQL | 16（镜像按 digest 固定） | `agentone-data/agentone-pg`，单实例，8Gi RBD |
| 平台镜像 | `agentone/phase1:v16` | 无镜像仓库，podman 构建 + 四节点 `ctr import` |
| Helm | 3.16.3 | 节点本机 |

## 4. 平台架构（P1/P2 已交付）

- **API**（2 副本，NodePort **30088**，内置控制台）、**Worker**（4 副本）、**Reconciler**（1 副本），命名空间 `agentone-system`；运行时命名空间 `agentone-runtime`。
- **账本** `provider/task_ledger.py`：PostgreSQL；状态 QUEUED/CLAIMED/RUNNING/RECOVERING/SUCCEEDED/FAILED/CANCELLED；`FOR UPDATE SKIP LOCKED` 原子领取；fence 代次；租约过期进入 RECOVERING；恢复观测绑定 `recovery_epoch` + `runtime_ref`，必须持久化 `observation_id` 才能决议；副作用先登记后调用，`CALL/OWNED_DUPLICATE/BUSY/OBSERVE/DONE`；成功与释放分离（`release_state`）；`(tenant,kind,idempotency_key)` 幂等 + 请求哈希。
- **恢复策略**：已登记调用意图后，暂未发现运行时**不自动重排**；运行时存活/已完成 → 终止并显式 FAILED，不重跑；only 从未发起创建才 requeue。
- **三类运行时**：Container（K8s Pod）、microVM（官方 `cubesandbox` SDK）、VM（KubeVirt：containerDisk 根盘 + Block RBD 数据盘 + cloud-init 写 `/dev/vdb`，停机后特权 Pod 读取）。
- **持久资源**：对象（RGW S3，每用户 bucket，平台共享 S3 身份）、文件（每用户 CephFS RWX，helper Pod 操作）、模板注册表。
- **VPC 账本**（v16）：`vpcs` 表；VLAN 200–1000 全局唯一；10.64.0.0/12 按 /24；advisory lock；幂等；释放后可复用。
- **测试**：账本 18/18；恢复加固 6/6；三类运行时端到端均 SUCCEEDED/RELEASED。

关键目录：

```
provider/task_ledger.py          账本
agentone/{api,worker,runtime,store,files,storage,vpc,config}.py
tests/test_task_ledger.py
tests/test_phase1_recovery.py
deploy/phase1/{platform.yaml,Containerfile,build-image.sh,create-secrets.sh,README.md}
deploy/cluster/{deploy-cube.sh,cephadm/*,cube-chart-v0.7.3/,rook-v1.20.6/（仅历史）}
docs/cluster/*.md
evidence/{phase1,phase2}/2026-11-20/
```

节点路径：`/opt/agentone-bootstrap`（部署入口）、`/root/agentone-build`（镜像构建上下文）、`/root/agentone-ceph-private`（Ceph 私钥文件，0600）、`/root/agentone-phase1/admin-token`（管理员令牌，0600）。

**凭据位置（不要写入仓库）**：K8s Secret `agentone-system/{agentone-auth,agentone-db,agentone-s3}`、`agentone-data/agentone-pg`、`cube-system/cube-*`、`ceph-csi/csi-*-secret`；节点 root 私有文件。

## 5. 已确认的架构决策（用户确认）

1. workspace 访问：平台数据 API 为主，预签名 URL 为辅；VM 可按需挂专属卷。
2. 出口：Container/VM/microVM **统一走平台出口代理**，按目标+端口白名单。
3. microVM 访问用户内网：**仅 L3**（经 VPC 网关/出口代理），不做二层直连。
4. 运行时凭证：**平台 API 代理**，沙箱内不放 S3 长期密钥。
5. P3 VPC 首期范围：Container/VM 二层接入；microVM 走 L3。

详细流量矩阵与授权分层见 `网络架构与安全策略-定稿.md`。

## 6. P3 当前进度

已完成：

- VLAN 数据面实测（199–1000）、外部网络网关确认（192.168.3.254）。
- VPC 账本/API（唯一、幂等、释放复用），v16 上线。
- Multus thick 4.1.0（4/4）+ bridge 插件补齐。
- Whereabouts 0.8.0（4/4 + CRD）；跨节点 Pod 分别获得 10.64.0.11 / 10.64.0.10，ping 0% 丢包。
- 二层接入验证在 ebn0001/ebn0003 完成，测试资源已清理。

未完成（Codex 接手）：

1. **per-VPC 宿主网络自动化**：按 VPC 账本在四节点幂等创建/删除 `bond_virt.<vlan>` + `br-vpc-<vlan>`；生成/删除 NAD（bridge + whereabouts IPAM，range 为该 VPC 的 /24，网关 .1）。建议做一个特权 DaemonSet（hostNetwork + hostPID），读取 VPC 表或由 API 写入的 CR/ConfigMap，带重试与每节点状态回报。
2. **VPC 删除两阶段**：当前账本在标记 DELETED 时立即释放 VLAN；必须改为“RELEASING → 等 netd 确认桥/VLAN 与 NAD 已删除 → 再释放 VLAN”，避免残留流量与 VLAN 复用冲突。
3. **Container/VM 接入 VPC**：任务/Agent 增加 `vpc_id`；Container 用 Multus 注解；VM 用 `spec.template.spec.networks` 的 multus 网络 + bridge binding。注意：K8s NetworkPolicy 只治理主 CNI，VPC 二层流量需在宿主桥/nftables 上做隔离。
4. **隔离策略**：agent 命名空间默认拒绝 172.16.3.0/24、10.34.3.0/24、其他 agent；只放行平台 API/MCP/数据 API/DNS；VPC 流量不得到达管理/存储/控制面。RGW 目前在存储网（10.34.3.14/15:8080），需限制 agent 仅能访问 S3 端口，或经平台数据 API 代理。
5. **统一出口代理**：Container/VM/microVM 统一走代理；外部下一跳 192.168.3.254（VLAN 199）；实现白名单、审计、限流。Cube 用其 `network` 出口策略指向代理。
6. **平台数据 API 代理与 agent 凭证**：目前 API 使用用户令牌，agent 没有独立短期凭证；需按 agent 签发短期 token，并以 `users/<uid>/agents/<aid>/...` 前缀做对象级授权。共享 S3 身份不要下发到沙箱。
7. **VPC 验收**：同 VPC 跨节点互通、不同 VPC 隔离、管理/存储不可达、删除后安全回收。当前只验证了单 VPC 二层互通。

## 7. 已知限制与坑

- **Cube 按实例 VLAN 不支持**（v0.7.3 只有出口策略）→ microVM 只做 L3，不要试图改 chart 强行接 VLAN；如确需，另行评估 Cube 网络层改造。
- **Cube 日志接口 500**：`GET /sandboxes/{id}/logs` 依赖宿主机 `/data/log/CubeShim`，容器内未挂载；microVM 输出取自 `commands.run` 返回值。
- **KubeVirt 安装器的 Job 不支持自定义容忍**：安装时临时摘除过 `cube.tencent.com/control` 污点（已恢复）；virt-handler/CDI 通过 CR nodePlacement 容忍该污点。
- **VM 执行固定 60 秒 cloud-init 预算**；VM 根盘为 ephemeral containerDisk，持久系统盘/克隆未启用。
- **Whereabouts 首轮分配有 1–2 分钟 leader election 延迟**。
- **镜像无仓库**：podman 构建 + `ctr -n k8s.io images import`，四节点逐一导入；`localhost/` 前缀需 tag 成 `docker.io/...`。
- **Docker Hub 不可达**：用 `docker.m.daocloud.io` 镜像源（PostgreSQL 已按 digest 固定并与官方比对）。
- **文件接口**每次操作起 helper Pod（5–15 秒），每用户 1Gi；**对象接口**使用共享平台 S3 身份。
- **PostgreSQL 单实例**、无外部备份，灾备未完成；`size=2/min_size=2` 下单节点故障会使部分 PG 停写（用户已接受）。
- **平台与任务 Pod 需要容忍** `control-plane` 与 `cube.tencent.com/control` 污点，否则只能落到 hci0001。
- **Cube 组件**：chart 本地 fork（`deploy/cluster/cube-chart-v0.7.3`），改动包括 `cube-cidr-guard`、`checkCIDR=false`、`cidrSkipConflictCheck=false`、proxy hostIP；升级必须用 `deploy/cluster/deploy-cube.sh`（四个 `-f` 覆盖文件缺一不可）。
- **CSI**：用 `deploy/cluster/cephadm/apply-csi.sh`；domainlabels 与 metrics 18080 是必须项；不要手改 live DS。
- **Rook 清单**：`rook-v1.20.6/` 是历史，禁止应用。

## 8. 入口与运维

- 控制台/API：`http://<管理IP>:30088/`（管理员令牌在节点 `/root/agentone-phase1/admin-token`）。
- K8s API：172.16.3.16:6443；CubeProxy 30080/30443/30090；RGW Service `ceph-csi/ceph-rgw`。
- 部署/升级：`deploy/phase1/platform.yaml` + `create-secrets.sh`；Cube 用 `deploy-cube.sh`；CSI 用 `apply-csi.sh`。
- 回滚：`kubectl delete -f deploy/phase1/platform.yaml`；Ceph/Cube 不受影响；账本与平台表保留。
- 证据：`evidence/phase1/2026-11-20/`、`evidence/phase2/2026-11-20/`；网络测试记录在各阶段报告。

## 9. 给 Codex 的建议起点

1. 先读 `网络架构与安全策略-定稿.md` 和 `Phase3-进展报告.md`。
2. 实现 netd DaemonSet + VPC 两阶段删除，把“VPC 创建/删除”从账本闭环到数据面。
3. 再做 Container 接入（工作量最小），用同一 VPC 跑跨节点与跨 VPC 隔离验收。
4. 之后做 VM 接入；最后做统一出口代理与 agent 短期凭证。
5. 每阶段更新 `部署执行记录.md` 并保留证据；不要重复初始化 Ceph OSD 盘、不要清系统盘/本地数据盘。
