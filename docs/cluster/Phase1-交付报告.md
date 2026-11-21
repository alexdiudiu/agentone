# Phase 1 交付报告：集群版平台跑通

日期：2026-11-20
状态：代码与部署已完成，验收演练结果见第 3 节。基础设施（K8s/Ceph/Cube）此前已验收。

## 1. 交付内容

| 组件 | 说明 |
| --- | --- |
| 任务账本 `provider/task_ledger.py` | P1.1 硬化：租约有效期校验、副作用代次与调用许可、NOT_APPLIED 原子再登记、恢复观测代次 CAS、成功与释放分离、入队 `(tenant,kind,key)+请求哈希`。本轮追加：CANCELLED 终态可释放、恢复发现 settle 窗口 + 二次发现 |
| API `agentone/api.py` | 登录、Agent 创建/删除、任务提交/查询/日志/取消；Bearer 令牌；内置控制台 |
| Worker `agentone/worker.py` | 原子领取、心跳、副作用登记、运行时创建/执行、完成与释放；租约丢失即停写 |
| Reconciler `agentone/worker.py` | 租约回收 → RECOVERING → 观测（alive/gone/unknown）→ 接管/终止/失败；待释放资源回收；孤儿扫描 |
| Container 适配器 | Kubernetes Pod（`agentone-runtime`），标签绑定任务与租户，日志与退出码来自 Pod |
| microVM 适配器 | 官方 `cubesandbox` 0.8.0 SDK：create / commands.run / pause-resume / kill；元数据写入 `agentone.job`、`agentone.tenant` |
| 部署 | `agentone/phase1:v8`，API×2、Worker×4、Reconciler×1，NodePort 30088，跨节点 soft spread |
| 身份 | `platform_users` / `platform_agents`；任务 `tenant=user_id`，API 强制校验归属 |

## 2. 关键语义

- **领取**：`FOR UPDATE SKIP LOCKED` + 每次领取递增 `fence_token`；所有 Worker 写操作校验 owner/fence/state **以及租约未过期**。
- **租约过期**：进入 `RECOVERING`（绝不直接回 QUEUED），递增 `recovery_epoch`；旧观测/旧决议因代次不匹配被拒。
- **运行时仍存活**：终止运行时并确认消失后，任务置 `FAILED` 而非重试，避免命令副作用重复；运行时已消失或从未创建才允许重排。
- **创建结果不确定**：副作用 UNKNOWN，先观测；恢复侧有 5 秒 settle 窗口并二次发现，避免把“刚创建、尚未可见”的运行时误判为未创建。
- **完成 ≠ 释放**：`complete()` 只置 `release_state=PENDING`；只有实际删除成功才写 `runtime_state=terminated`。
- **取消**：QUEUED/CLAIMED/RUNNING/RECOVERING 均可取消，运行时交由 reconciler 释放；CANCELLED 现在是可释放终态。

## 3. 验收结果

| 验收项 | 结果 | 证据 |
| --- | --- | --- |
| Container 端到端任务 | SUCCEEDED，exit 0，release RELEASED，stdout 正确 | `evidence/phase1/2026-11-20/e2e.txt` |
| microVM 端到端任务 | SUCCEEDED，exit 0，release RELEASED，stdout 正确 | 同上 |
| 双/多 Worker 并发领取 | 4 任务全部 SUCCEEDED，`attempts=1`，无重复执行 | `drills.txt` |
| Worker 崩溃（运行中） | 租约过期 → RECOVERING → 终止运行时 → FAILED，`attempts=1`，release RELEASED，运行 Pod 0 个 | 同上 |
| 取消运行中任务 | CANCELLED，运行时被删除，release 收敛 RELEASED | 同上 |
| 四节点调度 | 4 个并发任务 Pod 分别落在 ebn0001/2/3、hci0001 | 同上 |
| 跨租户隔离 | 第二用户列表为空；读取/提交/取消/删除他人资源全部 404 | `isolation.txt` |
| 账本状态机回归 | 18/18 通过（真实 PostgreSQL） | `ledger-tests.txt` |

### 验收期间发现并修复的缺陷

1. `claim()` 未返回 tenant，Worker 首次执行失败；
2. `release_*` 不接受 CANCELLED，取消任务无法释放；
3. 恢复时单次发现存在竞态，可能重复执行（已加 5 秒 settle 窗口 + 二次发现）；
4. 越权取消返回 409，泄露任务存在性（改为 404）；
5. 已完成的运行时对象在重排时被当作“已消失”而未删除，形成孤儿（重排前显式删除）。

### 收口加固（进入 P2 前的最后一批）

- **孤儿扫描**：不再依赖 2000 条任务批次；逐个运行时按其 `job_id` 精确查库，查库失败一律不删除；只删除终态、release 已完成且 ref/执行代次匹配的运行时。
- **运行时四态**：适配器区分 `missing / alive / completed / unknown`。`completed` 表示命令可能已产生副作用，任务显式失败并清理，**绝不重排**；`unknown` 保留回收责任。
- **创建结果未知**：只要登记过调用意图，暂未发现运行时也不自动重排；Container 使用确定性对象名 + 创建冲突接管 + job/tenant 校验，Cube 无同等约束时保守失败。
- **释放**：没有 `runtime_ref` 时先按任务身份发现运行时；发现失败或创建结果未知时保留待回收，不提前标记 RELEASED。
- **验收**：新增 6 项加固测试全部通过（2001 条历史任务下合法运行时不误删、completed 不重放、未知创建不重排/不提前释放、迟到运行时被回收、发现失败保留责任、DB 失败不删除）；v8 线上重跑取消/并发/Worker 崩溃演练通过，残留任务 Pod 为 0。

未做完整演练、但由单测覆盖的边界：删除失败保留待回收、NOT_APPLIED 连续崩溃、旧观测跨代次。Cube 的 pause/resume 与跨节点恢复沿用 2026-11-20 已完成的验收。

## 4. 已知限制

1. **Cube 日志接口不可用**：`GET /sandboxes/{id}/logs` 返回 500（CubeMaster 期望宿主机 `/data/log/CubeShim/...`，容器内未挂载）。microVM 的输出来自 `commands.run` 的返回，暂停/恢复后的历史日志不可取。
2. **结果可能未知时禁止自动重试**：已登记调用意图后，即使暂未发现运行时也不自动重排；运行中 Worker 崩溃且运行时仍存活/已完成时，任务显式失败并清理，不自动重跑。需要重跑时由用户重新提交。
3. **数据库单点**：单实例 PostgreSQL on RBD，无 HA；故障靠 Pod 重调度 + 卷重挂载，期间 API 不可用。
4. **无外部备份**：灾备未完成，文档保持此状态。
5. **单管理员令牌**：尚无用户自助注册、令牌轮换与角色细分；令牌存于 Secret 与节点 root 文件。
6. **镜像分发手工**：节点无可用镜像仓库，使用 podman 构建 + `ctr import`，四节点逐一导入。
7. **无 VPC**：任务运行在默认 Pod 网络；microVM 出网由 Cube 策略控制。
8. **孤儿清理窗口 10 分钟**：未入账资源由扫描器按年龄回收。
9. **控制面节点承载任务**：为满足四节点调度，平台与任务 Pod 显式容忍 `control-plane` 与 `cube.tencent.com/control` 污点。

## 5. 回滚

- `kubectl delete -f deploy/phase1/platform.yaml`（删除 Deployment/Service/RBAC/ConfigMap）。
- 本地 XFS、Ceph、Cube、账本数据保留；平台表在 `agentone` 库，删除前先备份。
- 镜像 v1–v4 均在四节点 containerd 中，可回退 Deployment 镜像标签。

## 6. 下一阶段（P2）

VM（KubeVirt+CDI）、RBD 系统盘/数据盘、文件与对象接口、模板/镜像管理、三运行时统一状态/配额/取消/超时/删除语义；先完成 Cube 按实例 VLAN 的可行性验证，再进入 P3 VPC。
