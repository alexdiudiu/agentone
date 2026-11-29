# v47 启动性能与 Memory 检索预览证据（2026-11-29）

候选镜像 tag `v47-memory-pool-preview-20261129-05`，清单摘要 `sha256:e97237c68967f9350957e04d54411527e913f4552b0d3e3bce6ccc4738ec4ffe`，源码归档 SHA256 `90bdb1fbf1cd1d3e74749be31f0cbc31caaf4636aad93310dbd8527527e1c28a`。预览 API/Worker/Reconciler 为 1/2/1；正式未升级。

本目录只保留脱敏汇总。逐轮原始事件、资源 ID 与日志在控制节点私有目录：

- `/root/agentone-build-v47-memory-pool-20261129-05-cold/cold-30.json`
- `/root/agentone-build-v47-memory-pool-20261129-05-warm/warm-30.json`
- `/root/agentone-build-v47-memory-pool-20261129-05-container/container-30.json`
- `/root/agentone-build-v47-pool-20261129-04-{cold,warm}/`：上一摘要冷/热对照原始数据。

## 测量方法

`tests/performance_baseline.py` 在预览入口提交 BYO 单步运行时（无模型调用），逐轮等待产品终态与账本释放，读取持久化阶段事件。同一脚本、同一合成 owner、同一工作负载分别在池关闭（冷）和池容量 1（热）下各 30 轮；Container 30 轮为冷路径。时间为低负载观测，样本 P95 不是容量或 SLO 承诺。

## 结果摘要

| 组合 | n | 命中 | 中位数 | 样本 P95 | 终态/释放 |
| --- | --- | --- | --- | --- | --- |
| Cube 冷 | 30 | 0 | 2092.75 ms | 2604.72 ms | 全成功/全释放 |
| Cube 热 | 30 | 27 | 1109.15 ms | 2094.09 ms | 全成功/全释放 |
| Cube 热·命中 | 27 | 27 | 1104.87 ms | — | 全成功/全释放 |
| Cube 冷回落（热池开启时） | 3 | 0 | 2093.88 ms | — | 全成功/全释放 |
| Container 冷 | 30 | 不适用 | 2102.40 ms | 2253.25 ms | 全成功/全释放 |

池命中时创建段中位数 30.7 ms，`runtime_create_started → workspace_ready` 为 615.8 ms（创建 30.7 + 首次联系 558.5 + 工作区 26.6），低于 1 秒目标；完整轮次仍包含排队与客户端 0.5 秒轮询，命中中位数 1104.9 ms。

同一脚本在上一摘要 `e92824b4...` 上：Cube 冷 3233.67 ms、Cube 热命中 3185.10 ms、Container 冷 3265.70 ms。本摘要的改善同时来自预热池和 PostgreSQL 连接复用（工作区就绪段 366→26 ms），不能全部归因于池。

## 现场验收

- 双 owner 并发：一项命中、一项冷回落；随后第三轮命中新实例；三个 runtime_ref 不同，guest 私有标记未串用，均 SUCCEEDED/RELEASED；命中终态约 1740.9/1099.4 ms。
- 控制器重启：空闲池 guest 由账本恢复到 RELEASED，条目 RETIRED，只读 GET 确认实际 missing。
- 关闭容量并排空：活动池条目归零，实际 guest 归零。
- 两轨检索真实验收：session 候选 7 天 TTL、接受后保留 TTL、真实向量点按 revision 命中、session 语义命中、长期项词法+语义+精确 key、应用精确隔离、过期隐藏并删除向量、Embedding 故障词法降级、2000 字预算、探针向量清理。
