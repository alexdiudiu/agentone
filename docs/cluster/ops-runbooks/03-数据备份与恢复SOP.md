# 03 数据备份与恢复 SOP

- 文档版本：v1.0
- 更新日期：2026-12-26
- 适用范围：AgentOne 生产/预览 PostgreSQL、配置、CephFS/RGW 数据备份与恢复
- 维护角色：平台运维负责人
- 密级：内部运维资料（已脱敏，不含密码、Token、DSN、kubeconfig）

## 1. 目标与原则

规范 AgentOne 数据备份、恢复演练和灾难恢复，确保发布/清理/故障处置可回退：

1. 备份先行：任何发布、清理、schema 变更前必须有可核验备份；
2. 生产隔离：灾难恢复先在独立临时 PostgreSQL/独立 `*_test` 目标库验证，不直接覆盖生产库；
3. 最小暴露：备份文件节点私有 0700/0600 root 所有，不放入共享 CephFS、仓库、日志、截图或聊天记录；
4. 数据保护：生产业务数据未经用户确认不得清理；预览/测试数据清理按已确认策略执行；
5. 可审计：记录备份时间、对象、SHA256、大小、校验/恢复结果与执行人。

## 2. 备份对象与位置

| 对象 | 位置/方式 | 备份策略 |
|---|---|---|
| 生产 PostgreSQL | `agentone-data/agentone-pg-0`，库 `agentone` | 发布前、清理前、重大变更前执行 `pg_dump --format=custom` |
| 预览 PostgreSQL | 同实例，库 `agentone_preview` | 预览升级或清理前按需备份 |
| 配置与 Deployment | `agentone-system` 的 `agentone-config` / `agentone-preview-config`、三组件 Deployment | 导出 JSON 快照，记录 ConfigMap diff |
| 节点共享制品 | `/data/agentone-artifacts`（CephFS） | 共享文件通常不做整目录覆盖式恢复；发布制品（如 codex/claude/materials/nodes）保留，不做未授权清理 |
| 对象存储 RGW | 桶 `agentone-turn-artifacts`、`agentone-u-<用户ID前缀>` | 依赖数据库引用核对；删除对象必须有明确授权；桶本身保留 |
| 节点系统/网络配置 | systemd 单元、路由策略等 | 变更前保留单元文件与 `ip rule`/`ip route` 导出 |

## 3. 备份操作步骤

### 3.1 备份前检查
- [ ] 确认目标库名（生产 `agentone` / 预览 `agentone_preview`），避免误连；
- [ ] 记录备份开始 UTC 时间、当前镜像/候选摘要、执行人；
- [ ] 检查数据库 Pod Running、PVC Bound、节点磁盘空间充足（备份文件一般数百 KB～数百 MB，视数据量而定）；
- [ ] 记录关键数据行数（租户、用户、Agent、Runtime、会话、turns、jobs、usage、model_connections 及在途任务数）。

### 3.2 数据库备份
1. 在节点创建私有目录：`/root/agentone-backups/<标识>/`，权限 `0700`，属主 root；
2. 使用 `agentone-pg-0` 内的 `pg_dump` 导出 custom 格式：
   - `kubectl -n agentone-data exec agentone-pg-0 -- pg_dump -U agentone -d agentone --format=custom > <私有目录>/production-before-<标识>.dump`
   - 预览数据库将库名替换为 `agentone_preview`，输出文件单独命名；
3. 不在命令行/日志/终端历史中写入数据库密码或 DSN；使用 Pod 内已有认证或现成安全通道；
4. 备份完成后执行 `chmod 600`、`chown root:root`，并生成 `sha256sum`。

### 3.3 配置与 Deployment 快照
- `kubectl -n agentone-system get cm agentone-config -o json > <目录>/agentone-config-before.json`
- `kubectl -n agentone-system get deploy agentone-api agentone-worker agentone-reconciler -o json > <目录>/production-deploys-before.json`
- 预览相应替换为 `agentone-preview-config` 与三个 preview Deployment；
- 生成 `SHA256SUMS-before`；文件权限 0600；目录 0700。

### 3.4 校验
- 确认 dump 文件非空；可用 `pg_restore --list <dump>` 检查可读性；
- 核对 SHA256 与文件一致；
- 每日/发布后保留备份，不要用未验证的备份覆盖旧可用备份。

## 4. 恢复演练（推荐先做）

目标：在不触碰生产流量的前提下证明备份可用。

1. 在控制节点或隔离环境启动临时 PostgreSQL 16 容器（仅临时使用，不与生产网络混用）；
2. 在临时实例创建独立数据库 `agentone_restore_test`（名称以 `_test` 结尾，满足破坏性测试保护）；
3. 将生产 custom dump 恢复到该测试库，核对：
   - 表数量与备份时一致；
   - 核心表行数（tenants/platform_users/agents/sessions/turns/jobs/usage/model_connections）与备份前记录一致；
   - 新版本候选所需的加法表/列可被候选镜像启动初始化，且原数据不丢失；
4. 如需演练清理脚本，只在独立 `*_test` 库执行，禁止连向生产库；
5. 验证完成后立即停止并删除临时容器与临时库（保留备份文件）。

## 5. 生产恢复流程（数据损坏/灾难场景）

1. **停止扩散**：暂停发布/清理操作；保留现场日志与备份；确认是否可先回滚镜像解决；
2. **再次备份当前状态**：即使数据异常，也先对当前库做一份只读 dump 保留证据；
3. **隔离恢复**：在独立 PostgreSQL 实例或新目标库恢复选定备份，完成表数量、关键行数、外键/索引与业务抽样核对；
4. **变更审批**：由负责人确认恢复点、数据丢失窗口与切换方案；
5. **切换**：按变更单切换生产连接/服务并启动候选一致版本；切换前不可直接覆盖生产库；
6. **恢复后验证**：健康接口 200、Pod Ready、租户/管理员/模型连接/策略数据正确、无在途异常任务；
7. **复盘**：记录耗时、恢复点、根因、改进项。

## 6. 数据清理与保留规则

- **预览/测试数据**：新逻辑不兼容或验收完成后，按已确认范围清理预览测试资源；清理前备份预览库；不得动生产配置。
- **生产数据**：客户/业务数据、账号、租户、模型连接等未经明确授权不得删除；如需清理，必须：
  - 先备份生产库并记录 SHA256；
  - 确认 `active_jobs=0`、`active_turns=0`；
  - 明确清理范围与保留项（例如保留默认租户、管理员、平台内置模板/工具/MCP、模型来源内置项）；
  - 清理脚本先在独立 `*_test` 演练；
  - 清理时避免 `TRUNCATE ... CASCADE` 误删被保留的平台表（如 `tool_versions` 可能通过外键级联）；对被引用表先检查依赖；
  - 清理后核对剩余非空表、租户/用户、管理员连接与平台配置，再做健康检查。
- **对象存储**：删除桶内对象须用户明确授权；保留桶本身；删除前核对数据库引用/对象键，日志记录数量；不要删除未知来源桶。

## 7. 存储检查要点

- 制品写入前：`findmnt -n -M /data/agentone-artifacts -o FSTYPE` 必须为 `ceph`；
- 数据库 PVC：`kubectl -n agentone-data get pvc agentone-pg` 应为 Bound，StorageClass `ceph-rbd`；
- 如 CephFS 挂载缺失/类型错误/容量告警：停止制品写入，记录节点、挂载输出与事件，升级存储/基础设施处理，禁止把数据写本地盘伪装共享存储；
- 共享存储/RGW 组件归属基础设施范围，AgentOne 运维不做未授权重启/删除。

## 8. 快速核对命令（只读）

```bash
kubectl -n agentone-data get pod,svc,pvc
kubectl -n agentone-data exec agentone-pg-0 -- pg_isready -U agentone -d agentone
kubectl -n agentone-system exec -i deploy/agentone-api -- python -c "from agentone import config; from provider.task_ledger import Ledger; db=Ledger(config.DB_DSN); print(db.current_database())"
findmnt -n -M /data/agentone-artifacts -o FSTYPE
```

（数据库具体行数/在途任务统计见《05-日常巡检与常见告警处置手册》。）

## 9. 参考文档

- 《01-集群拓扑与组件清单》
- 《02-生产发布与回滚SOP》
- 《05-日常巡检与常见告警处置手册》
