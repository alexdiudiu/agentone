# 切换到 cephadm 管理的独立 Ceph

2026-11-19 用户明确要求：独立 Ceph，未来服务 OpenStack；复用现有四台服务器；清理原有 Rook 方案。该要求覆盖此前 Rook 部署决策，不再继续 Rook 或将其保留为外部集群控制器。

## 管理边界

Ceph 通过 cephadm + Podman + systemd 在四台主机上运行，不由 Kubernetes 编排。三 MON、双 MGR、四节点共12 OSD，继续使用每台原批准的三块4TB盘；双副本 size=2/min_size=2、host故障域、存储网10.34.3.0/24不变。K8s三控制/四Worker保留。系统盘、/data/cubelet、containerd/kubelet本地盘不清理。

K8s后续用独立Ceph CSI接入，不使用原rook-ceph驱动/namespace/CRDs。OpenStack未来使用独立池和CephX身份，不与K8s共享管理凭证。本轮不部署OpenStack。

## 清理依据和范围

清理前全量核对仅发现两个PVC，均位于agentone-storage-validation命名空间，是本次创建的1GiB验收卷；对象bucket列表为空。没有Agent One业务部署或用户生产数据。相关命令结果将保存到evidence/cluster-deploy/2026-11-19。

顺序：停止验收Pod/Job → 删除验收PVC/PV并等待卸载 → 删除Rook存储CR和StorageClass → 设置CephCluster官方cleanupPolicy并删除 → 验证四节点cleanup Job → 卸载旧CSI及Rook控制器、RBAC、CRDs和namespace → 核验12个OSD盘无旧Ceph/LVM残留、节点无CephFS/RBD残留挂载及旧监听端口。只有确认残留属于旧FSID 9815b6d3-b93f-423b-a43d-f1d8ecdb00ef时才清理。

## 重建和资源预留

先核验Podman及cephadm版本与当前CULinux兼容，镜像通过官方源下载、摘要校验、离线分发。Ceph独立运行后，Kubelet需额外预留原由Ceph Pod requests核算的6 CPU/24GiB；系统预留从10 CPU/60GiB调整到16 CPU/84GiB（含OS/K8s、Cube运行时和Ceph），并在kubeadm全局配置中同步，防止K8s和Ceph重复承诺资源。

先完成三MON/双MGR/12OSD及双副本验证，再创建RBD、CephFS、RGW，部署独立CSI。重新进行供卷、跨节点挂载、S3读写删除及VM启动盘验证。Ceph管理生命周期独立，但物理节点、网卡和故障域仍与K8s共享。

## 已发现的兼容性问题

Rook验收中PVC创建成功，但当前CULinux5.10内核拒绝RBD映射参数ms_mode；不是Rook/cephadm部署方式决定是否支持VM系统盘。重建后必须验证并解决Ceph CSI/用户态客户端与内核的组合，不能只把管理器换成cephadm便宣称系统盘已可用。S3验收曾返回403，未成功创建业务bucket；新集群重新配置身份、zone/realm与签名验证。

切换进行中，尚未宣称独立Ceph部署完成。

## 版本与兼容性决策

独立集群使用Ceph Tentacle20.2.5及同版本cephadm，CULinux维护源Podman3.4.4。当前发行版Podman缺catatonit，需补齐官方静态init工具后才能引导。K8s CSI独立部署时选与5.10内核兼容的客户端组合；上游Rook维护者讨论已确认ceph-csi3.16+的ms_mode与5.10内核不兼容，3.15.1为已知可用候选，必须实测后放行。参考：https://github.com/rook/rook/discussions/16988 。不因此改回Rook，也不直接跳过内核映射验证。

## 17:38 引导依赖修复

CULinux Podman缺失catatonit，首次引导在容器版本检查阶段退出，未创建守护进程或集群。已从openSUSE官方v0.2.1发布下载静态init，SHA256为8293951eaa7767fa411e3b89777bd01bc5e56db9ba6d145ad10cc4d05b01e961；四节点安装到Podman预期路径并验证podman run --init成功，再重试bootstrap。

### 独立 CSI 接入兼容基线

新集群 FSID：14c719f4-e3fd-11f1-afe4-1866da56f35a；三个 MON 均为 10.34.3.11/12/14。Ceph CSI 固定 3.15.1，以避开当前 CULinux 5.10 内核不接受 ms_mode 映射参数的问题，最终以实际 RBD 挂载验收为准。CSI 客户端使用限定池/文件系统权限的专用 AES 密钥，服务端及管理密钥保留 aes256k。旧内核兼容会保留 Ceph 密钥健康告警，不屏蔽。参考：https://docs.ceph.com/en/tentacle/rados/configuration/auth-config-ref/ 。驱动只管理卷；Ceph 服务生命周期继续由主机外部 cephadm 管理。
