# 当前网络部署边界

本目录承载四节点 VPC/netd、隔离和统一出口配置，属于当前主线。

| 文件 | 用途 |
| --- | --- |
| `network-control.yaml` | 网络控制器与 netd、ConfigMap/RBAC 等 |
| `network-policy.yaml` | 主 CNI 上的工作负载策略；不能替代 VPC 第二网卡规则 |
| `egress-proxy.yaml` | 统一代理，外部 VLAN 199 |

以 [网络定稿](../../docs/cluster/网络架构与安全策略-定稿.md)、[P3 验收](../../docs/cluster/P3-验收报告.md) 和当前代码为依据。报告的历史通过不替代升级后现场验收；FDB 身份来源和 microVM 同节点端口约束的整改是否关闭须单独核实。

平台 Batch A 与网络组件使用独立镜像版本。升级平台时不要无意更换 netd，也不要因为网络清单镜像较旧就擅自统一 tag。部署前确认各节点镜像和实际差异，按具体文件操作，不递归 apply deploy 目录。

VPC 释放必须走两阶段回收，不能手工提前复用 VLAN/IP。外部地址只在授权范围内选取并检查冲突。保留系统盘、Ceph 和既有宿主链路。
