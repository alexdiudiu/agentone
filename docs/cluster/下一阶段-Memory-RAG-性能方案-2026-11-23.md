# 下一阶段方案：Memory、真实 RAG 与性能基线

日期：2026-11-23
状态：**只读盘点与方案稿，待审核；不进入实现。v33 预览仍需收口，正式 v32 不切换。**

## 1. 当前事实

- v32 正式入口冻结，单租户、单实例 PostgreSQL、单区域。
- v33 隔离预览：`http://172.16.3.14:18090/`，独立 `agentone_preview` 数据库，镜像 `agentone/phase1:batch-a-v34`；v32 数据/入口未改。
- 已有显式 KV Memory（session/long_term，CAS、scope、应用/用户隔离）、Skills、lexical-v1 Knowledge、固定 MCP、代码/Browser 工具。
- 未实现：自动记忆提取、向量检索、Qdrant、BGE-M3、Mem0、RAG 文档解析/索引、控制台知识处理进度、warm pool。
- v33 未关闭：F02 历史 `Failed to fetch` 根因未确认；T02/T03/T07/T10/C01 的 v33 浏览器回归未全部重跑；C01 首次接入总耗时未测。

## 2. 目标架构

```text
PostgreSQL       产品对象/权限/版本/任务/数据元信息/显式 KV Memory
Ceph RGW/CephFS  原始文档、解析产物、Workspace、导出与持久文件
Qdrant           向量索引（可从 Ceph 原文重建，不是唯一事实源）
Embedding 适配层  BGE-M3 自托管或兼容外部服务；模型/版本/维度固定
Memory 分层       会话上下文 | 用户显式长期 KV | 自动提取语义记忆
mem0              可选提取/检索编排候选，经适配层接入，不绕过 AgentOne 鉴权
```

### 2.1 Qdrant 选型建议

- 部署：官方 `qdrant/qdrant` 镜像，固定 digest；单副本 StatefulSet + 独立 RBD PVC（建议 20Gi 起）；不使用 Ceph RGW 作为在线数据目录。
- 持久化：PVC 保存 collection/WAL；每日 snapshot 导出到 Ceph RGW 独立 bucket/prefix；恢复流程演练。
- 资源预算初稿：1 CPU / 2GiB / 20GiB PVC；API 与 Qdrant 同 namespace，NetworkPolicy 仅允许 preview API。
- 不宣称 HA；单副本失败时检索不可用，产品需降级到 lexical-v1。

### 2.2 Embedding

- 路径 A：兼容 OpenAI Embeddings 的外部服务（需用户授权、数据不出境/不出租户）。
- 路径 B：CPU TEI + BGE-M3（候选 `ghcr.io/huggingface/text-embeddings-inference:cpu-1.9`，模型 `BAAI/bge-m3`）。
- 资源初稿：4 CPU / 8GiB，模型缓存 PVC 5GiB；需实测加载、延迟、吞吐；未确认 GPU 前不假设。
- 没经用户授权，不把私有文档发给外部 Embedding；发送前做数据分类与脱敏审计。
- 模型/维度变更必须新建 collection 或重建，禁止混写不兼容向量。

### 2.3 Memory 分层

- 会话上下文：现有 turn/history，不进入长期记忆。
- 显式长期 KV：继续 PostgreSQL，保留 revision/CAS、scope、审计、删除墓碑；为权威。
- 自动提取记忆：默认关闭；按 Agent Version 显式启用，记录来源 turn、提取模型/版本、置信度、更新规则；敏感信息过滤。
- mem0 候选：先用契约测试验证 add/search/update/delete、scope、CAS/审计、删除墓碑、隔离；只作为语义提取/检索适配器，不能让 mem0 成为权限边界或唯一数据源。

## 3. 工作包

### A. Memory 产品化

- API：在现有显式 KV 之上增加授权查看/编辑/删除（owner/app/end_user/agent/session scope）；管理员默认不读内容。
- 自动提取：显式开关、来源、更新规则、敏感信息过滤、可撤销。
- 控制台：按 scope 展示值、来源、revision、更新时间、适用范围；删除影响预览。
- 删除/索引一致性：先标记，再异步删 Qdrant point；失败可重试、对账、可观察。
- 验收：长期跨会话、会话不跨会话、并发 CAS、跨用户/应用隔离。

### B. 真实 RAG

- 文档格式首批建议：`.txt`、`.md`、`.csv`（PDF 需解析器与字体/扫描策略，单独验证后再宣称）。
- 流程：上传 → 原文 Ceph → 解析/分块 → Embedding → Qdrant collection → 知识版本 → 绑定 Agent Version → 检索 → 出处。
- 版本固定：知识版本不可变；旧会话/旧 Agent Version 不因新索引改变。
- 授权：服务端按 owner/app/end_user 过滤，不能依赖模型选 collection/filter。
- 失败：任务幂等、可重试、半完成/孤儿对账；控制台显示进度、失败原因、可用版本、检索调试。
- 验收集：固定答案、语义改写、无答案、更新、删除、跨用户/跨应用越权；不只凭一次模型回答。

### C. 性能基线

- 时间点：Deployment 创建、Session 创建、排队、调度、镜像准备、Container/Cube/VM 创建、首命令、Agent ready、执行、提交、释放。
- 分组：镜像缓存/未缓存、冷创建/复用、有/无模型；三运行时分别采样，原始样本/失败率/统计方法。
- 低负载起步；扩大并发/压力测试前提交负载、停止条件和隔离环境。
- warm pool 设计：复用 Cube lifecycle/snapshot 能力；池容量、租户隔离、原子领取、清洗、凭据、健康、回收、故障降级；本批只设计，不实施。

## 4. 资源预算初稿

| 组件 | 请求 | 上限 | 存储 |
|---|---|---|---|
| Qdrant | 500m / 1Gi | 1 / 2Gi | 20Gi RBD |
| TEI BGE-M3 | 2 / 6Gi | 4 / 8Gi | 5Gi 模型缓存 |
| Mem0 适配（可选） | 250m / 512Mi | 1 / 1Gi | 依赖 PG/Qdrant |
| 预览 API/worker | 现有预览规模 | 现有 | 独立 DB |

资源由 preview namespace ResourceQuota 限制；不影响 v32。

## 5. 迁移、备份、回退

- 新增 PostgreSQL 表/collection 版本为 additive；不在 v32 库执行。
- Qdrant collection 命名带 embedding 模型/维度/索引版本；重建从 Ceph 原文重放。
- 删除：原文标记 → 索引 point 删除 → 对账；保留审计，不做物理擦除承诺。
- 回退：关闭 preview feature flag，切回 lexical-v1 + 显式 KV；Qdrant/Mem0 可删除，不影响 v32。
- 任何正式库迁移须先提交具体迁移/备份/回退方案并审核。

## 6. 验收与交付

- 固定知识集和固定问答集；记录命中、出处正确性、无答案、延迟、成本。
- 端到端：新应用 → 绑定服务 → 上传知识 → 检索出处 → 保存长期偏好 → 新会话复用 → 另一用户/应用不可读 → 更新/删除收敛。
- 回归：版本固定、服务切换/回退、Workspace 历史、工具、三运行时、凭据撤销、资源释放。
- 未重测不得标为已通过；v32 历史结果与 v33 本轮结果分列。

## 7. 待审核决策

1. Embedding 路径：外部兼容服务 vs CPU BGE-M3（是否允许外部、是否有 GPU）。
2. 首批文档格式与大小上限。
3. 是否引入 mem0；若引入，只作为适配器还是默认提取器。
4. Qdrant 单副本是否接受（无 HA）。
5. 自动提取默认关闭是否满足目标。
