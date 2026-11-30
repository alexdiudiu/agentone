# Container 预热池：协议与当前进展（2026-11-30）

用户已批准新建 `agentone-pool` 命名空间与 Deployment 运行池 runner。目标是复用“预创建 Pod、领取后注入凭据、单次使用、用后回收”，不扩大 pods/exec 权限，不复用客户 Pod。

## 协议

1. **池 Pod 启动**：agentone 镜像以 `python3 -m agentone.pool_runner` 启动，只持有平台技术 token；调用 `POST /api/runtime/pool/register` 登记为 READY，不携带客户凭据/文件。
2. **Worker 分配**：容器 turn 的创建路径在 `enabled()` 时先尝试从 READY 条目原子领取；成功则记录 `runtime_ref=<pod>`、写入 `pool_assigned` 事件、跳过创建 Pod；失败回落冷创建。
3. **Runner 领取**：runner 轮询 `GET /api/runtime/pool/assignment`；平台返回该 job 的命令与**领取后才签发**的短期数据凭据；runner 在独立子进程中执行 bootstrap，完成后 `POST /api/runtime/pool/done`。
4. **完成/回收**：turn 终态后 worker 不再删除 Pod（无需 pool 命名空间删除权限）；runner 清理工作区并回到 READY；过期/关闭时标记 RETIRING，由 Deployment/运维回收。
5. **安全**：技术 token 仅用于登记/领取；客户凭据只出现在领取响应与子进程环境；entry 不存 token；每次任务独立子进程与工作区清理；取消/租约丢失由 runner 收到 retire 或子进程被杀。

## 已实现（工作区，测试通过）

- `agentone/container_pool.py`：`container_pool_entries` 表与 `ContainerPool`：`register`、`ready_count`、`assign`（同事务挑选 READY、记录 runtime、事件）、`assignment`（单次交付）、`done`、`retire`、`expire`。
- 配置：`AGENTONE_CONTAINER_POOL_TARGET`（0–2，默认 0）、`AGENTONE_CONTAINER_POOL_TOKEN`、`AGENTONE_CONTAINER_POOL_TTL`（30–600）。
- token 校验（常量时间比较）、过期回收、已领取 Pod 拒绝重复注册。
- 测试：`tests/test_container_pool.py` 本地 token/开关 + 独立 PostgreSQL 3 项；当前 local 181、PG 201。

## 未实现

- `pool_runner.py` 与 `POST /api/runtime/pool/register|assignment|done`。
- Worker 容器路径的 pool 分支（分配、跳过创建、等待 turn、pool-aware release、取消/租约处理）。
- `agentone-pool` Deployment/镜像入口、RBAC（runner 只需读 API；worker 不需要 pool 命名空间权限）。
- 现场双会话/故障/关闭回收验收与性能对照。

## 下一步

先实现 runner 与三个 API，再在 worker 增加受开关保护的 pool 分支；用 1 个副本做“命中/冷回落/单次使用/重启回收”验收，再评估 Container 启动收益。
