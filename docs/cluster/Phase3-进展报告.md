# Phase 3 进展报告：用户 VPC（首期 L2）

日期：2026-11-20
状态：**进行中（数据面已落地）**。VPC 账本、两阶段删除、netd/控制器、Multus/Whereabouts、Container 接入与隔离授权均已实现并验收；统一出口代理已对 Container/VM 生效（microVM 受 Cube 沙箱网络限制）；VM 二层接入、工作负载凭证仍待完成。

## 接管后的实现状态

已在本地实现 VPC 删除请求 ACTIVE → RELEASING，RELEASING 仍占用 VLAN/CIDR；重复删除幂等，API 返回 202，不再声称已经释放。新增 reserved 部分唯一索引及 generation 字段；初始化使用与分配相同的事务锁。专用 ledger_test 数据库两项集成测试通过：待回收 VLAN/CIDR 不复用、其他租户不能释放。尚未部署到生产集群，尚未实现最终删除提交，必须与节点数据面确认一起上线。

已确认产品规则：同一 VPC 内 agent 默认隔离，显式授权后互通；Multus 第二网卡不能仅依赖主 CNI NetworkPolicy。统一出口 VLAN199 的长期固定 IP 待用户分配，不能将此前临时测试地址直接当作已授权长期地址。

用户随后授权 VLAN199 使用 192.168.3.10–192.168.3.200；绑定前仍需地址冲突检测，尚未绑定任何地址。

新增本地实现：`agentone/netd.py`（K8s期望配置、本机接口归属、默认拒绝、带端点拒删）、`agentone/network_controller.py`（DB期望状态发布、节点代次确认、四节点新鲜ABSENT确认后释放）、`deploy/phase3/network-control.yaml`（独立ServiceAccount/RBAC、netd无数据库凭据）。节点输入与归属保护7项本地单测通过。新增的四节点确认释放测试和隔离Linux网络验收尚待执行。

现场测试过程中，工作站到多台节点SSH连接被关闭，API VIP和平台NodePort也超时，无法完成隔离网络测试。尚未构建新镜像、未应用netd部署、未修改生产VPC数据面；需恢复管理连通后继续，不能据此宣称P3完成。当前实现尚无端点白名单及Container/VM正式接入，桥默认拒绝所有业务转发。

## 1. 已完成

### 1.1 VLAN 数据面核查（`bond_virt`）

用临时 VLAN 子接口在四台节点上做了系统扫描（每个 VLAN 使用独立 /24，从 ebn0001 向
ebn0002/ebn0003/hci0001 三台探测，测试后已全部清理）：

| 范围 | 结果 |
| --- | --- |
| 198 及以下 | 不通 |
| **199 – 1000** | **全部 3/3 通** |
| 1001 及以上 | 不通（1000 通、1001 不通） |

结论：`bond_virt` trunk 的可用 VLAN 范围是 **199–1000**，约 **800 个**，10 个测试 VLAN
绰绰有余。先前“各端口允许列表不一致”的判断是测试方法造成的假象：当时同一主机同时挂了
多个 VLAN 且共用同一 /24，回包路由有歧义；改用每 VLAN 独立 /24 后四节点结果一致。

平台 VPC 分配范围已从 200–4000 收敛为 **200–1000**（v16），与交换机实际能力对齐。

### 1.1.1 外部网络（VLAN 199）

- 网段：**192.168.3.0/24**
- 网关：**192.168.3.254**（交换机，ARP MAC `98:f1:81:50:e2:35`；与管理网关 `98:f1:81:50:e2:44` 同一交换机）
- `192.168.3.1` 无设备应答（ARP INCOMPLETE）
- 在 ebn0001（192.168.3.250）与 hci0001（192.168.3.249）两台节点复核结果一致；临时 VLAN 199 接口已全部清理，地址未占用。

### 1.2 VPC 账本与 API（已部署 v16，验收通过）

- 表 `vpcs`：VLAN 200–1000 全局唯一（`ACTIVE` 部分唯一索引）、地址池 10.64.0.0/12 按 /24 顺序分配、网关 `.1`。
- 创建使用 `pg_advisory_xact_lock` 串行化分配，避免多副本重复分配。
- 幂等创建：`(tenant, idempotency_key)` 唯一，重放返回同一 VPC。
- 释放：标记 `DELETED`，VLAN 与 CIDR 立即回到可分配池。
- API：`POST /api/vpcs`、`GET /api/vpcs`、`DELETE /api/vpcs/{id}`。
- 实测：分配 200/10.64.0.0/24、201/10.64.1.0/24；幂等重放返回同一 ID；释放 201 后重新分配复用 201。

### 1.3 Cube 按实例 VLAN 可行性（结论：不支持）

v0.7.3 的 `PUT /sandboxes/{id}/network` 只接受出口策略（`allowInternetAccess`、`allowOut`、`denyOut`、`rules`），SDK 与 chart 也没有 VLAN/租户 L2 配置。microVM 接入用户 VPC 需要 Cube 网络层改造或替代接入方案，不能在本阶段直接宣称三运行时 VPC 隔离。

### 1.3 Multus 与 VPC 二层接入（已验证）

- **Multus**：thick 插件 v4.1.0 已安装，四节点 DaemonSet 4/4；bridge/host-local 等插件已补齐到 `/opt/cni/bin`。
- **数据面验证**：在 ebn0001 与 ebn0003 上创建 `br-vpc-200` + `bond_virt.200`，用 NAD 把两个 Pod 接入 VLAN 200，跨节点互 ping 成功（10.64.0.10 → 10.64.0.100，0% 丢包）。测试资源已全部清理。
- **IPAM 问题与解决**：`host-local` IPAM 每节点独立，两台节点都给 Pod 分了 `10.64.0.10`，跨节点冲突。已安装 **Whereabouts v0.8.0**（DaemonSet 4/4 + 两个 CRD），NAD 改用 `whereabouts` IPAM；复测两节点 Pod 分别获得 `10.64.0.11` 与 `10.64.0.10`，跨节点 ping 0% 丢包。首轮分配因 leader election 有约 1–2 分钟延迟，后续分配正常。

## 1.4 统一出口代理（2026-11-20，Container/VM 已验收）

- Squid 允许列表代理：Deployment 2 副本，ClusterIP 3128 + NodePort 31280；allowlist 在 ConfigMap 中维护（端口 80/443/8080/8443）。
- 注入：Container Pod env、VM cloud-init export、microVM `commands.run(envs=...)`；`NO_PROXY` 覆盖集群、管理网、业务网，避免内部调用绕代理。
- 验收：Container 和 VM 经代理访问 pypi 200；访问非允许域名被 403；清空代理后直连被 NetworkPolicy 阻断（VM 的 virt-launcher Pod 继承 managed 标签）。证据：`evidence/phase3/2026-11-20/egress-acceptance.txt`。
- microVM：Cube 0.7.3 沙箱默认网关 169.254.68.5，resolv.conf 指向不可达集群 DNS，模板 denyOut 私网；实测无 DNS、无直连出口，NodePort 代理不可达。Cube 原生 L7 策略（allow_out/deny_out）尝试未恢复 DNS。结论：microVM 当前无互联网访问，也不会绕过代理；需 Cube 数据面修复后接入。

## 2. 未完成（P3 剩余）

1. 安装 Multus + bridge CNI（或等价方案），按 VPC 动态创建 NetworkAttachmentDefinition（不预建 3801 个）。
2. Container 与 VM 接入 VPC：bridge VLAN 接入、IPAM 使用 VPC 的 /24、跨节点验证。
3. 隔离策略：VPC 流量不得到达管理网/存储网/控制面（宿主与网关侧规则），并做越权验证。
4. 删除流程：先断新绑定、回收运行时网络端点、确认无残留后再释放 VLAN；当前账本只做了 VLAN/CIDR 释放，数据面清理未接。
5. Cube 的 VPC 替代方案与改造量评估。

## 3. 阻塞与需用户处理

- ~~交换机端口允许 VLAN 列表~~：已实测为 **199–1000**，平台分配范围已收敛到 200–1000，不再是阻塞。
- **Cube 网络层**：若 microVM 必须进入用户 VPC，需要 Cube 侧支持按实例 VLAN 或提供可插拔网络后端；否则 P3 的 microVM VPC 只能标注为不支持。

## 4. 验收边界

- 已可验收：VLAN/CIDR 分配的唯一性、幂等、释放与复用。
- 未可验收：Container/VM 接入 VPC（软件侧未接入）、不同 VPC 隔离策略、VPC 删除后的数据面安全回收、三运行时 VPC 隔离（Cube 网络层限制）。VLAN 数据面本身已实测可用（199–1000）。

## 1.5 P3 完整批次收口（2026-11-21）

- Container 与 VM 均已接入 VPC：同 VPC 默认隔离、双向显式授权互通、跨 VPC 隔离；VM 使用 Multus bridge + 固定 MAC + 账本静态地址。
- IP/MAC 防伪：netd 按端点 MAC 白名单、MAC↔IP 绑定、IPv6 丢弃；VM 改 MAC/改源 IP 均被阻断。
- 统一出口实际走 VLAN 199（Squid 源地址 192.168.3.195/196，默认路由经 192.168.3.254），NetworkPolicy 收敛为 DNS + 代理 + 数据 API。
- 工作负载凭证：任务级短期 HMAC 令牌，数据 API 前缀级授权（objects/files），管理 API 拒绝工作负载令牌。
- 回收演练：并发删除、节点 NotReady、控制器重启均不会提前释放 VLAN/CIDR/IP；节点恢复后完成删除并释放。
- 剩余：microVM 出口（Cube 数据面问题，证据与选项见 `evidence/phase3/2026-11-21/microvm-egress-investigation.txt`）。
- 验收报告：`docs/cluster/P3-验收报告.md`。

## 1.6 审阅整改（2026-11-21）

- netd 改为每桥 ebtables 作用域 + 默认 DROP，先装规则后 up；新端口与 netd 暂停期间均 fail-closed。
- 端点入口/MAC/IP/ARP 绑定；跨节点上联绑定单独规则；冒用与 ARP 伪造实测阻断。
- files 路径规范化与目录内列举；短期凭证续期与任务终态撤销；930 秒任务实测续期。
- microVM 采用 proxy-only Cube 策略（allow 仅代理 NodePort），统一出口成立；guest DNS 限制记录为已知限制。
- 验收报告 §8 与证据目录 `evidence/phase3/2026-11-21-hardening/`。
