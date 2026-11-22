# Cube warm pool 实验方案（隔离预览）

日期：2026-11-22
状态：**调研/方案；未部署、未改 v32、未接入用户入口。**

## 1. 现有机制核验

Cube 0.7.3 chart 提供：

- lifecycle-manager 的 auto-pause / auto-resume 与 warm replicas；这是控制面高可用，不是 guest 预热池。
- cube-proxy 与 lifecycle-manager 协作的 pause/resume 回调；可用于恢复已暂停 sandbox。
- `dataSnapshotPack`、snapshot 相关 hostPath 和 template center 配置；可复用为模板/快照来源，但当前 chart 未提供“固定模板 guest 池”的原子领取 API。
- 因此不能把 lifecycle-manager 的 warm replica 当成 Agent 预热实例；需要平台侧池管理器，复用 Cube template/snapshot，不另造调度器。

## 2. 池契约（建议）

- 固定模板 + 固定入口；池实例不含用户凭据、私有文件、Memory。
- 原子领取：DB 行锁/唯一 token；容量上限、补池、TTL、节点故障、未知创建结果对账、回收、关闭开关。
- 领取后才绑定 workload token/session；使用后默认销毁；资源计入现有 Cube guest 预算。
- 不改变 v32 的 runtime 路径；预览入口独立 Feature Flag/namespace。

## 3. 基线后再比较

先完成 Cube create → first command → Agent/Workspace ready → first response → full execution 的分段测量，再比较 warm pool 的端到端用户延迟；不能用 SDK create 返回速度代替用户延迟。

## 4. 当前状态

- 机制核验：完成（chart 文档/values 检查）。
- 池管理器/预热实例：**未实现**。
- 实验：**未开始**；需先锁定 Cube 版本、模板、资源预算和 v32 性能基线。
