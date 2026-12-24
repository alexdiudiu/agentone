# 给 Claude Code 的 AgentOne v71 接管收尾任务

## 目标与工作边界

在当前 AgentOne 工作区接手 v71。先读 [AGENTS.md](../../AGENTS.md)、[CLAUDE.md](../../CLAUDE.md)、[根 README](../../README.md)、[集群索引](README.md)和[目录边界](仓库基线与目录边界.md)。核对 `git status --short`、当前预览 API/Worker/Reconciler 的实际镜像和运行时镜像，再确定候选基线。工作区包含未提交的 v70.1/v71 源码、已暂存文档和本地验收证据，保留这些改动。新增交付文件按仓库规则纳入 Git。

继续补齐预热池、Cube microVM、KubeVirt VM、自定义 BYO 镜像的真实在途 turn 接管。保持普通 Container 连续两次接管已验证的行为。只在预览或隔离环境工作，生产发布、v72 扩缩容和通用控制台优化均在本次范围之外。

## 交接基线

以 [接管矩阵](v71-接管场景矩阵复验.md)和[首次 Container 修复](v71-运行时接管与凭据换发.md)为准。矩阵最终记录的预览镜像为 `codex-v71-runtime-rekey-03`，OCI 清单摘要 `sha256:583a5e00f28dce4337f4332206cbfd43d121791728b318cb27af2aee3bc71a12`。本地组 305 项通过、164 项跳过，独立 PostgreSQL 349 项通过、0 项跳过，两组 0 失败。

| 场景 | 已验收状态 |
| --- | --- |
| 普通 Container 连续两次接管 | 同一 Pod 的 fence 从 1 经 2 到 3，旧完成请求与旧凭据续签均 409。最终 SUCCEEDED，1 条成功审计、1 条 Artifact、1 个文件版本。Pod 和换发 Secret 已删除。 |
| Cube microVM、KubeVirt VM | 两者均实际接管原运行时，旧提交和续签均 409。Guest 未收到新凭据，未提交成功结果。测试轮次撤销后已释放。 |
| 自定义 BYO 镜像 | 首次草稿返回 400。用临时预览许可和唯一测试摘要复跑后，原 Pod 真实接管，旧提交和续签均 409，无新凭据，未成功完成。资源释放，临时许可已恢复。 |
| 预热池 | 预览 Container、Cube 池均关闭，未取得真实池命中。 |

## 开发顺序

1. **先明确各驱动的可信交付通道。** 从 `agentone/worker.py` 的 `_adopt_alive` 和 `_monitor_adopted`、`provider/task_ledger.py` 的 recovery/lease/fence、`agentone/api.py` 的 `_job_context` 与完成和续签入口读起。当前 Container 路径在 `agentone/runtime.py` 绑定原 Pod UID 的 Secret 投影，`agentone/guest_bootstrap.py` 有有界等待，`agentone/product.py` 提交事务中复核 fence。复用这套约束，按各驱动实际支持的接口选择交付方式。部署需要新权限或共享组件变更时，先说明具体动作和影响。
2. **先做一个非 Container 闭环。** 优先评估 Cube SDK 是否能通过受信控制面向账本确认的原 Sandbox 私有交付新凭据，并核对租户、Job、实际运行时引用和版本。交付前后验证旧凭据无法完成或自助升级，新凭据只用于当前 fence。通过真实 turn 后，再评估 VM 可用的 Guest 交付通道。VM 当前 cloud-init 只注入启动凭据。
3. **自定义 BYO 明确客户端契约。** 核对 `agentone/http_runtime.py` 和 `examples/byo_image_agent/`。规定兼容客户端如何取得换发凭据、识别明确的 fence 冲突和重试，以及旧客户端的失败语义。用唯一标签、固定摘要的专用测试镜像验收，检查预览使用的镜像许可，结束后回收临时许可与资源。
4. **预热池逐个核验。** 检查 `agentone/container_pool.py`、`agentone/pool_runner.py` 和 `agentone/warm_pool.py`。分清 Container 与 Cube 的启动、分配、账本归属转移和释放责任。优先在隔离环境准备一个专用可控容量，先用实际分配记录证明池命中，再注入单任务故障。覆盖当前未启用的两类池，确认被接管任务释放与剩余池资源回收。

## 安全与验收要求

- 旧 fence 拒绝保持有效。禁止仅凭旧 bearer token 换领新 fence，禁止放宽完成事务的锁和 fence 校验。新凭据需绑定当前账本租约和受信观测确认的原 Runtime，保留 tenant、服务、会话与应用范围。禁止泄露凭据及把回收义务写成已完成来换取测试通过。
- 凭据交付必须容忍传递延迟与连续接管。仅在 API 明确拒绝旧 fence 时有界重试。未知副作用沿现有账本观测和恢复路径收敛。验证已接受请求的重复提交无法再生成结果或产物。
- 每个场景在 Gate 前确认测试 Guest 已开始执行、持有 Worker 租约，预览没有其他在途任务，再只中断已核实的组件。记录实际镜像、Runtime ID、Job ID、turn ID、接管事件与 fence 变化。最终核对真实 turn 成功、唯一成功审计、唯一 Artifact 和文件版本、内容一致、账本释放与实际 Runtime 消失。失败轮次要收敛并清理，另报成功路径未覆盖。
- 按 [测试入口](../../tests/README.md)跑 local 与隔离 `*_test` PostgreSQL 回归，再用唯一候选镜像复验普通 Container 连续接管和本批次场景。节点制品写入前验证 CephFS 挂载；受限备份留在节点私有目录。按仓库约定处理镜像回切、数据库迁移和共享资源边界。
- 每轮给出已实现、已部署、已验收、失败和未覆盖项及证据路径。以真实预览证据判断 v71 是否可收尾，保留测试审计并清理本轮测试资源。停在预览验收记录。
