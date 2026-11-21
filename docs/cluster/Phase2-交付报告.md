# Phase 2 交付报告：三运行时与持久资源

日期：2026-11-20
状态：VM、microVM、Container 三类运行时均已通过平台端到端验收；持久资源接口已可用。限制见第 4 节。

## 1. 交付内容

| 组件 | 说明 |
| --- | --- |
| KubeVirt | v1.5.3（与 K8s 1.32 同期），virt-api/controller 2/2，virt-handler 四节点 4/4 |
| CDI | v1.61.5，apiserver/uploadproxy/deployment 就绪 |
| VM 运行时 | `agentone/runtime.py::VmRuntime`：containerDisk 根盘 + Block RBD 数据盘；cloud-init 执行命令并把输出/退出码写入 `/dev/vdb`；适配器停机后通过短命特权 Pod 读回；创建/执行/停止/恢复/删除齐全 |
| Container 运行时 | Kubernetes Pod（P1 已有），四节点调度 |
| microVM 运行时 | CubeSandbox SDK（P1 已有），支持 pause/resume |
| 对象接口 | RGW S3，每用户独立 bucket `agentone-u-<id>`；PUT/GET/LIST/DELETE；平台独立 S3 身份（`agentone-platform`） |
| 文件接口 | 每用户 CephFS RWX 卷（`agentone-files-<id>`，1Gi）；LIST/WRITE/READ/DELETE，通过短命 helper Pod 执行 |
| 模板接口 | `platform_templates` 注册表：Container 镜像、Cube 模板、VM containerDisk 引用；创建 Agent 时可指定模板 |
| 统一动作 | API 提供 stop/resume；VM 用 runStrategy 切换，Cube 用 pause/resume，Container 明确不支持暂停 |
| 部署 | `agentone/phase1:v13`，API×2 / Worker×4 / Reconciler×1，入口不变（NodePort 30088） |

## 2. 验收结果

| 项 | 结果 | 证据 |
| --- | --- | --- |
| Container 任务 | SUCCEEDED，exit 0，RELEASED | `evidence/phase2/2026-11-20/runtimes.txt` |
| microVM 任务 | SUCCEEDED，exit 0，RELEASED，guest 内核 6.6 | 同上 |
| VM 任务 | SUCCEEDED，exit 0，RELEASED，guest 内核 5.15 | 同上 |
| 对象接口 | PUT/GET/LIST/DELETE 全部通过，删除后 404 | `storage.txt` |
| 文件接口 | 写入、列表、读回均通过（CephFS） | 同上 |
| 模板接口 | 创建/列出/删除通过 | 同上 |
| VM 数据持久化 | VM 停机后由 helper Pod 从 RBD 块设备读回命令输出 | `runtimes.txt` |

## 3. 关键设计

- **VM 执行协议**：根盘用 containerDisk（不依赖每次 CDI 导入）；命令经 cloud-init 执行，输出与退出码写到独立的 Block 模式 RBD 数据盘；适配器停机后读取该盘。这一协议在 2026-11-20 用原始 PoC 验证过：guest 写出 `AGENTONE_EXEC_OK 6.8.0-147-generic`，宿主 hexdump 读回一致。
- **资源归属**：VM/Container/Cube 资源均带 `agentone.io/job`、`tenant`、`fence` 标签；恢复与孤儿扫描按任务精确查库并校验代次（P1.1 收口逻辑对 VM 同样生效）。
- **存储身份分离**：平台对象使用独立 RGW 用户，不复用 Cube 的 `cube-runtime` 身份。

## 4. 已知限制

1. **Cube 按实例 VLAN 仍不支持**：v0.7.3 的网络接口只有出口策略（allowInternetAccess/allowOut/denyOut/rules），chart 无 VLAN 配置。P3 的 microVM VPC 需要 Cube 网络层改造或替代接入方案。
2. **VM 执行使用固定 60 秒 cloud-init 预算**：镜像较慢或命令启动较晚时可能取不到输出；后续应改为轮询完成标记。
3. **VM 根盘是 ephemeral containerDisk**：VM 的持久系统盘/快照克隆（CDI smart clone + VolumeSnapshotClass）尚未启用；持久数据通过独立 RBD 数据盘与 CephFS 提供。
4. **文件接口每次操作启动 helper Pod**（约 5–15 秒），每用户 1Gi 配额，未做容量/并发配额管理。
5. **对象接口**每用户一个 bucket，使用平台共享 S3 身份；尚未为每个用户下发独立 S3 凭据。
6. **模板接口是引用注册表**，不做镜像构建与分发。
7. **stop/resume API 对一次性任务是尽力而为**：Worker 持有租约期间暂停运行时会使本次执行失败并由对账收敛；真正的长驻会话运行时（session）留待后续。
8. **KubeVirt 安装约束**：安装器的 Job 不支持自定义容忍，安装时临时摘除了 `cube.tencent.com/control` 污点并已恢复；virt-handler/CDI 通过 CR 的 nodePlacement 容忍该污点。
9. 数据库仍为单实例、无外部备份；灾备未完成。

## 5. 下一阶段（P3）

按既定规划实现用户 VPC 的首期 L2 能力：VLAN 分配账本、bond_virt 接入、三运行时网络适配、同 VPC 跨节点互通与租户隔离。开工前先验证 Cube 网络层改造量；若无法按实例绑定 VLAN，需明确 microVM 的替代接入方案后再宣称三运行时 VPC 隔离。
