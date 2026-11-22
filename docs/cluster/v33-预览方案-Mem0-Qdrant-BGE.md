# v33 隔离预览方案：Mem0 / Qdrant / BGE-M3

日期：2026-11-22
状态：**方案与版本锁定清单；未部署、未替换 v32、未修改 Memory/RAG 后端。**
边界：v32 用户验收期间保持不动；本方案只在独立 namespace/独立入口验证，不向用户验收环境切换。

## 1. 目标架构

```text
Agent Version / Session
  ├─ 显式 KV Memory：PostgreSQL（现有 agentone）
  └─ 可选语义 Memory Provider：Mem0 OSS（独立服务）
        └─ Qdrant（独立向量存储）
Knowledge（v33 预览）
  ├─ 原文：Ceph RGW / CephFS
  ├─ 索引：Qdrant 独立 collection（与 Memory 分离）
  └─ Embedding：BGE-M3（自托管）
```

- 原始文件只进 Ceph RGW/CephFS；Qdrant 只存向量与引用，不存原始文档。
- Memory 与 Knowledge 使用不同 Qdrant collection、不同 API 权限和删除语义。
- 不将私有文档发送到外部 Embedding；BGE-M3 自托管。

## 2. 必须先锁定的版本与镜像

当前仓库没有已批准的 Mem0/Qdrant/BGE 镜像或版本清单，**未完成选定，不能部署**。实施前必须补齐：

- Mem0 OSS：固定 commit/tag、Python 依赖锁、许可证、所有持久状态（history、metadata、向量、缓存、队列）必须写 PostgreSQL/Qdrant，禁止默认 SQLite/临时目录。
- Qdrant：固定镜像 digest、独立 RBD PVC、collection schema、snapshot/restore。
- BGE-M3：固定模型权重 digest、推理服务镜像、CPU/GPU 资源、最大输入、超时；模型文件从受控来源获取。
- Embedding 服务只接受内网调用；不接公网 Embedding API。

## 3. 资源预算（待现场核实）

| 组件 | 最小预算 | 说明 |
|---|---|---|
| Qdrant | 1 CPU / 2 GiB / 20 GiB RBD | 独立 PVC，不共用业务盘 |
| BGE-M3 | 4 CPU / 8 GiB（CPU 基线） | 若 GPU 可用另批；冷启动/模型加载单独计 |
| Mem0 Provider | 0.5 CPU / 1 GiB | 依赖 PostgreSQL/Qdrant，不落 SQLite |
| 预览 namespace | 独立 | 不占用 v32 用户 namespace；设置 ResourceQuota/LimitRange |

需先测单条 embedding 延迟、批量吞吐、内存峰值；若超出四节点预算，停止预览，不挤压 v32。

## 4. 权限、迁移、删除与回退

- 权限：owner/application/end_user 三层；跨应用/用户隔离单独验收；管理员默认不读私有文档。
- 迁移：先双写/离线索引，不改变 v32 读写路径；PostgreSQL 显式 KV 仍为权威。
- 删除：原始文件删除 → 引用标记 → Qdrant point 删除 → 索引重建验证；不得只删向量留下可恢复原文。
- 索引重建：固定 embedding 版本 + 文档版本 + checksum；重建幂等，可从 Ceph 原文重放。
- 回退：关闭预览入口/Feature Flag，切回 lexical-v1 与显式 KV；Qdrant/Mem0 可删除，不影响 v32。
- 任何迁移不在 v32 数据库上执行；使用独立 preview DB/Qdrant。

## 5. 评测

同一批中文文档和问答集，对比：

- 当前 lexical-v1：命中、引用正确性、无答案处理、延迟；
- 向量方案：相同指标 + embedding 延迟/成本 + 索引重建时间；
- 跨应用/最终用户隔离：单独负向测试。
- 不允许把私有文档发给外部服务；评测记录只保存哈希/标题/命中，不保存敏感原文。

## 6. 当前状态

- 方案：已形成。
- 版本锁定：**未完成**（无批准镜像/模型 digest）。
- 隔离部署：**未实施**。
- 数据迁移/删除/重建/回退：**未实施**。
- 不宣称 v33 可用；v32 保持稳定。
