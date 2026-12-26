# 02 生产发布与回滚 SOP

- 文档版本：v1.0
- 更新日期：2026-12-26
- 适用范围：AgentOne 生产 `agentone-system` 控制面滚动发布、验证与回滚
- 维护角色：平台运维负责人
- 密级：内部运维资料（已脱敏，不含密码、Token、DSN、kubeconfig）

## 1. 目标与原则

用于规范 AgentOne 生产镜像/配置升级和回滚，保证：

1. 发布前可检查、可备份、可回退；
2. 发布时尽量不中断服务，保持副本数不缩容；
3. 发布后健康、配置、数据、接口均可核对；
4. 发生异常时能按既定步骤恢复上一可用版本，并保留现场证据。

**发布原则**：仅更新镜像与必要的 `AGENTONE_AGENT_IMAGE`；不修改无关 env、Secret、Service、NodePort、网络、存储、其他命名空间；不删除平台内置资源；不覆盖生产数据。生产发布不要求在 Agent 沙箱内执行，由具备权限的运维人员按变更单执行。

## 2. 发布前检查清单（Pre-flight）

### 2.1 健康与在途任务
- [ ] 生产 `/health` 200、`/ready` 200、`/` 200、`/next/` 200；
- [ ] 生产 `agentone-api` 2/2、`agentone-worker` 4/4、`agentone-reconciler` 1/1 Ready；
- [ ] 预览 4 Pod Ready（确认预览未受影响）；
- [ ] 数据库 `active_jobs=0`、`active_turns=0`（无排队/运行中/待释放任务）；如有在途任务，等待其完成或按变更单处理；
- [ ] `agentone-runtime` / `agentone-pool` 无异常堆积的测试/任务 Pod。

### 2.2 备份（必须）
在发布前创建节点私有备份目录 `/root/agentone-backups/<发布标识>/`（0700，文件 0600，root 所有）：

1. 生产数据库 custom 格式备份：`production-before-<标识>.dump`；
2. `agentone-config` JSON 快照：`agentone-config-before.json`；
3. 三个生产 Deployment JSON 快照：`production-deploys-before.json`；
4. 生成 `SHA256SUMS-before` 并核对 dump/config/deploy 文件非空、校验和可读；
5. 记录当前镜像摘要、ConfigMap 中 `AGENTONE_MODEL_ALLOWED_ORIGINS` 值、当前副本数；
6. 备份不得复制到共享 CephFS、仓库、日志或聊天记录。

### 2.3 镜像准备
- [ ] 新候选镜像已构建并通过本地/PG/前端/预览验收；
- [ ] 四个节点 containerd 均已导入同一镜像，manifest 摘要一致；并在四节点给 `docker.io/agentone/phase1@sha256:<digest>` 打 digest 引用；
- [ ] 记录新候选 digest 与上一版本 digest（用于回退）。

## 3. 发布步骤

### 3.1 开始
1. 在变更单中记录开始时间（UTC）与执行人、候选 digest。
2. 仅修改生产 ConfigMap `agentone-config` 的 `AGENTONE_AGENT_IMAGE` 为新候选 digest。
3. 仅把 `agentone-api`、`agentone-worker`、`agentone-reconciler` 三个 Deployment 的首个容器镜像替换为新候选 digest（不缩容、不改 env/envFrom/探针/副本数/args）。

### 3.2 滚动等待
- 对三个 Deployment 执行 `kubectl -n agentone-system rollout status deploy/<name> --timeout=240s`；
- 等待旧 ReplicaSet Pod 完全退出，确认最终只有新镜像 Pod；
- 如滚动卡住：保留 `kubectl describe pod`、Events、API/Worker 日志，按回滚流程评估恢复，不得盲目删除 Pod 或强制扩缩容掩盖问题。

### 3.3 发布后验收（必须逐项执行）
1. **Pod/镜像**：生产 7 个核心 Pod（API 2/2、Worker 4/4、Reconciler 1/1）Ready；`ref` 与 `imageID` 均为新候选 digest；无旧镜像 Pod 残留。
2. **接口**：`/health` 200、`/ready` 200、`/` 200、`/next/` 200；登录页资源版本（如 `app.js?v=...`）与候选一致。
3. **配置差异**：与备份比较，ConfigMap 变化键仅 `AGENTONE_AGENT_IMAGE`；三个 Deployment 的 `env`/`envFrom`、副本数、探针与发布前一致。
4. **数据库兼容**：核对表数量（加法表只增不减）、关键业务数据行数不被清理/重置；如新增表/种子初始化应在候选验收中已覆盖。不得在发布后擅自清理生产数据。
5. **业务只读冒烟**：用平台管理员令牌只读调用 `/api/model-origins`、`/api/admin/model-origins`、`/api/model-connections` 等，确认内置来源、管理员连接与既有租户数据正常；不打印 Token。
6. **预览**：确认预览 Pod 与 `/ready` 未受生产发布影响（除非本次同时发布预览）。
7. **在途任务**：最终 `active_jobs=0`、`active_turns=0`。

### 3.4 发布完成记录
保存：发布前后 Pod/镜像摘要、ConfigMap 差异摘要、Deployment env 对比、接口状态码、数据库表/关键行数摘要、备份 SHA256、执行时间线。日志与证据不得包含密码、Token、应用凭据明文。

## 4. 回滚流程

### 4.1 触发条件
发布后出现以下任一情况且无法快速定位修复：`/ready` 非 200、核心 Pod 无法 Ready、模型来源/控制台/API 大面积不可用、数据异常写入、策略/认证异常导致业务阻断。

### 4.2 应用回滚（首选）
1. 立即暂停新变更并记录现场（Events、Pod 状态、日志摘要、受影响接口、request_id）。
2. 将生产 `agentone-config.AGENTONE_AGENT_IMAGE` 和三个 Deployment 镜像恢复为上一可用 digest（如候选 12 `docker.io/agentone/phase1@sha256:481c50d721b2e9c25f0d2bf61e017e341a707f537000040dd04f9ab00aaee02d`）；确保旧镜像仍在节点 containerd。
3. 等待三项 Deployment rollout 完成；核验 Pod `ref`/`imageID` 为旧 digest，接口 `/health`、`/ready`、`/`、`/next/` 200。
4. 核对数据库与旧版本兼容；**加法 schema 通常无需回删表/列**，不得在回滚时直接 drop 表或清理数据。若旧版本不兼容新增 schema，应停止流量并升级为专项数据恢复流程。
5. 记录回滚时间线、根因初判、后续修复计划。

### 4.3 数据回滚/恢复
如发布造成数据损坏或错误写入：
- 不要在生产库直接执行 destructive restore 或覆盖；先保留现场并做新备份；
- 通过独立临时 PostgreSQL 实例/独立 `*_test` 目标库恢复备份、核验数据与 schema 后，按专项变更审批切换到恢复库；
- 详细步骤见《03-数据备份与恢复SOP》。

### 4.4 回滚后验证
- 生产/预览健康状态恢复正常；
- 登录与模型来源/连接接口可用；
- 无残留新版本 Pod/旧版本混合运行；
- 保留备份、事件记录与回滚报告。

## 5. 禁止事项

- 禁止缩容生产副本、删除 Deployment/Namespace/PVC/Secret 来“快速恢复”；
- 禁止修改与本次镜像无关的 ConfigMap 键、环境变量、Service、NodePort、存储与共享命名空间；
- 禁止把备份、Token、DSN、密码写入仓库、报告、日志或截图；
- 禁止在未做备份与未确认 `active_jobs/active_turns=0` 时发布；
- 禁止未经验证直接升级镜像；发布前必须已在预览完成同候选验收。

## 6. 快速检查命令（只读）

```bash
kubectl -n agentone-system get pods -o custom-columns=NAME:.metadata.name,READY:.status.containerStatuses[0].ready,REF:.spec.containers[0].image,IMAGEID:.status.containerStatuses[0].imageID
kubectl -n agentone-system rollout status deploy/agentone-api --timeout=240s
kubectl -n agentone-system rollout status deploy/agentone-worker --timeout=240s
kubectl -n agentone-system rollout status deploy/agentone-reconciler --timeout=240s
curl --noproxy '*' -sS -o /dev/null -w '%{http_code}\n' http://172.16.3.14:30088/ready
curl --noproxy '*' -sS -o /dev/null -w '%{http_code}\n' http://172.16.3.14:30091/ready
```

## 7. 参考文档

- 《01-集群拓扑与组件清单》
- 《03-数据备份与恢复SOP》
- 《04-NodePort与Tailscale路由排查SOP》
- 《05-日常巡检与常见告警处置手册》
