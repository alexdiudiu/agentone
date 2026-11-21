# 历史制品：请勿应用（DO NOT APPLY）

本目录下的 Rook 1.20.6 清单（crds/common/csi-operator/operator/toolbox）属于
**已废弃的 Rook 方案**，仅作为 2026-11-19 的决策与清理证据保留。

现状（2026-11-20 起）：

- 存储由 **cephadm 独立管理**的 Ceph 20.2.5 提供，FSID `14c719f4-e3fd-11f1-afe4-1866da56f35a`。
- Kubernetes 通过 **独立 ceph-csi 3.15.1**（`ceph-csi` namespace）接入，
  渲染清单见 `../cephadm/csi-rbd-rendered.yaml`、`../cephadm/csi-cephfs-rendered.yaml`。
- `rook-ceph` namespace、Rook CRD/Operator/RBAC 均已删除。

任何 `kubectl apply -f` 指向本目录的操作都会把旧的 Rook 控制器和 CRD 重新引入，
与独立 Ceph 冲突。部署入口只用 `deploy/cluster/deploy-cube.sh` 和
`deploy/cluster/cephadm/apply-csi.sh`。

如需复查清理过程，证据在 `evidence/cluster-deploy/2026-11-19/rook-*`。
