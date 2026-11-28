# v42d 预览 worker-kill 验收（2026-11-26）

环境核对：

- 预览 API / worker / reconciler：`agentone/phase1:batch-a-v42d`，均 Ready。
- 预览数据库：`agentone_preview`（脚本内再次校验）。
- 预览入口：`http://172.16.3.14:30091`（NodePort 直连后端）。
- 删除目标：仅 `app=agentone-preview-worker` 的 Pod；正式 worker 未触碰。

## 结果：通过

| 验收项 | 结果 | 证据 |
|---|---|---|
| 账本存在 `recovery_adopted` 事件 | 通过 | `ledger_adopted=true` |
| 账本终态 SUCCEEDED | 通过 | job `state=SUCCEEDED` |
| Turn SUCCEEDED | 通过 | turn `state=SUCCEEDED` |
| Execution SUCCEEDED | 通过 | execution `state=SUCCEEDED` |
| 产物无重复 | 通过 | `slow-artifact.txt` 恰好 1 个，且仅新增该文件 |
| 用量无重复 | 通过 | turn 用量 +1，model_call 0 |
| 运行时 Pod 消失 | 通过 | `agentone-task-383b6793d1af4c20` 已删除 |
| 账本 RELEASED | 通过 | `release_state=RELEASED`，`runtime_state=terminated` |
| 会话保持 ACTIVE | 通过 | session `state=ACTIVE` |

关键 ID：

- Job：`383b6793-d1af-4c20-9ae8-94d3ebaccad6`
- Turn：`f6a52ccf-c904-44bf-bbb8-570de5154e27`
- Execution：`6a523a53-31a0-42f8-b555-691a13098da3`
- Runtime：`agentone-task-383b6793d1af4c20`
- 接管前：`RUNNING / alive / NONE`；接管后：`SUCCEEDED / terminated / RELEASED`。

证据文件：

- 节点：`/root/agentone-preview/worker-kill-v42d-evidence.json`
- 仓库副本：`evidence/v42/worker-kill-20261126.json`

脚本：`tests/batch_a_worker_recovery.py`（仅选择预览 worker，带镜像一致性、Service selector/NodePort、账本库名校验）。一次性验收账号 token 已删除。

结论：adopt、guest 回调、运行时回收三段均按预期收敛；正式切换仍待其余验收项与 Codex 复审。
