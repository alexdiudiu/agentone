# 四节点集群部署入口（2026-11-20 收敛后）

## 当前组件

| 层 | 版本/位置 |
| --- | --- |
| Kubernetes | v1.32.13，3 控制面 + 4 Worker，API VIP 172.16.3.16 |
| Ceph | 20.2.5，cephadm 独立管理，FSID 14c719f4-e3fd-11f1-afe4-1866da56f35a |
| Ceph CSI | 3.15.1，`ceph-csi` namespace，RBD + CephFS |
| CubeSandbox | chart 0.7.3，`cube-system`，含 CubeS3lvol |

## 部署顺序

1. **CSI**：`cephadm/apply-csi.sh`
   - 由官方 chart 3.15.1 + `cephadm/csi-rbd-values.json`/`csi-cephfs-values.json` 渲染；
     rendered 文件是实际 apply 的制品，values 是唯一可复现的源。
   - 两个必须保留的本地设置：`topology.domainLabels`（否则 RBD PVC 报
     `no topology key found on CSINode`）、RBD nodeplugin metrics 18080
     （8080 被 Cube cube-egress 占用）。
2. **Cube**：`deploy-cube.sh`
   - 四个 `-f` 覆盖文件缺一不可（见脚本头部）。
   - `bootstrap.nodeInit.checkCIDR=false` + `cube-cidr-guard` 是配套的一对：
     上游检查会把 cube-dev 自身误判为冲突；guard 只忽略 cube-dev/cube-*，
     管理网、存储网、其他路由仍然拦截。
   - `cubeNode.network.cidrSkipConflictCheck=false` 保持开启，负责 Service/Pod CIDR 预检。
3. 节点前置（一次性，已生效）：`90-agentone-inotify.conf` 放到
   `/etc/sysctl.d/` 后 `sysctl --system`；四节点当前为 watches=524288、instances=1024。

## 文件地图

| 文件 | 用途 |
| --- | --- |
| `deploy-cube.sh` | Cube 唯一升级入口 |
| `cephadm/apply-csi.sh` | CSI 唯一应用入口 |
| `cephadm/csi-*-values.json` | CSI 源 values（可重新渲染） |
| `cephadm/csi-*-rendered.yaml` | 实际 apply 的清单 |
| `cephadm/cube-s3lvol-values.yaml` | Cube 集群覆盖值（非密） |
| `cephadm/rgw-service.yaml` | `ceph-csi/ceph-rgw` Service + Endpoints |
| `cephadm/agentone-pg.yaml` | 平台 PostgreSQL（P1），单实例 + RBD |
| `cephadm/create-pg-secret.sh` | 首次创建 PG 凭据（已存在则拒绝轮换） |
| `provider/task_ledger.py` | P1 任务账本（PostgreSQL，原子领取/租约代次/恢复状态机） |
| `tests/test_task_ledger.py` | P1 验收（需 LEDGER_DSN 指向测试库） |
| `rook-v1.20.6/` | **历史，禁止应用**，见该目录 README |
| `90-agentone-inotify.conf` | 节点 inotify 上限 |

## 硬约束

- OSD 盘是每节点三块指定 WWN 的 4TB 盘，**禁止重新初始化/清盘**。
- 保留系统盘、`/data/cubelet`、containerd/kubelet 本地盘。
- Ceph 保持 `size=2 / min_size=2`，不擅自降低。
- 密钥只放 root 私有文件（0600）或 K8s Secret；`cube-runtime.values.yaml` 不入库。
- 从 Mac 打包 chart 必须 `COPYFILE_DISABLE=1 tar ...`，否则 `._*` 文件会让 Helm 解析失败。
