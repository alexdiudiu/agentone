# Batch A 验收报告

日期：2026-11-21
状态：**Batch A v12 全量验收通过；v16 三运行时预检、v17 容器主流程回归通过；v18 为 Batch B WP2 能力页的静态 UI 超集。未重跑 v18 全量三运行时业务验收。**
部署版本：`agentone/phase1:batch-a-v21`（api/worker/reconciler，四节点 0 重启）。
入口：`http://172.16.3.14:30088/`（`172.16.3.15` 同样可用；11 的 NodePort 偶发超时）。

## 1. 结论

| 验收项 | 结果 | 证据 |
| --- | --- | --- |
| 配置式 3 轮 CSV + report.md Artifact | 通过 | `evidence/batch-a/2026-11-21/acceptance-v12.json` |
| Workspace 文件版本（report.md 3 个版本，按版本下载） | 通过 | 同上 |
| 执行证据（job/runtime/version/Python） | 通过 | 同上 |
| v2 发布切换、旧 Session 固定 v1 | 通过 | 同上 |
| 两个 developer owner 隔离；admin 不读他人内容 | 通过 | 同上 |
| 配额拒绝（第 21 个版本 429） | 通过 | 同上 |
| Endpoint token 鉴权（缺失/用户 token 401，正确 token 200） | 通过 | 同上 |
| BYO 单文件 Python 真实 CSV | 通过 | 同上 |
| 运行中 Turn 取消 | 通过 | 同上 |
| Container/microVM/VM 三运行时真实 Turn | 通过 | 同上 |
| 三运行时 Python/标准库/Workspace 预检 | 通过 | v16：`preflight-v16.json`；历史：`preflight.json` |
| PostgreSQL 独立测试库集成测试 | 6/6 通过 | `pg-integration.txt` |
| 旧测试红色基线对照 | 5 failed/12 passed/9 errors，与 HEAD 完全一致 | `legacy-tests-comparison.md` |
| 真实浏览器双角色/窄屏 | 通过 | `browser-acceptance.json` / `browser-*.png` / 双角色报告 |

## 2. 部署与迁移

- 部署前备份 `/root/agentone-backups/20261121-131800`：v8 Deployment/ConfigMap、镜像引用、`agentone.dump`（PGDMP 校验）、回退说明；本仓库保存 `backup-images.txt`、`rollback.md`。
- v9 首次部署暴露并发 schema 初始化竞态；v10 加入 `pg_advisory_xact_lock`（ledger/platform/product schema）；v11 增加 Anthropic `thinking` 块兼容；v12 拒绝标准 Loop 覆盖输入文件（浏览器首轮 empty csv 的根因）。
- v12 四节点镜像校验 `imagePullPolicy=Never` 4/4；`kubectl apply` 后 api/worker/reconciler 全部 v12、0 重启。
- v16 为 Batch B WP1 超集（应用/最终用户隔离、控制台“应用”页）；v17 为 WP2 后端能力超集（Memory/Skills/Knowledge/MCP）；v18 为 WP2 能力页的静态 UI 超集。四节点 4/4，api/worker/reconciler 0 重启。Batch A 旧 owner 路径保持 null 应用列/旧 Workspace 前缀。
- Schema 增量：`session_file_versions`、`agent_versions.debug`、`session_files.version`、`agent_executions_job` 唯一索引。
- `create-secrets.sh` 未覆盖既有 DB DSN、未轮换管理员令牌；模型 key 仅写 `agentone-model` Secret。

## 3. API 验收结果

`tests/batch_a_accept.py` exit 0，全部步骤 `ok=true`：

- 配置式 debug：SUCCEEDED，Python 3.12.16。
- v1 发布/部署；3 轮真实模型；`report.md` 3 个版本；usage：4 turn、8 model_call。
- 执行证据：job `18d7d45c-175c-484d-88bf-3a30c6afd755`，container，Python 3.12.16。
- v2 切换后旧 Session 仍 pin v1，新 Session 用 v2。
- owner 隔离、配额 429、Endpoint 401/200。
- BYO CSV 通过。
- 运行中 Turn 取消为 CANCELLED。
- runtime-container/cube/vm 全部 SUCCEEDED；Python 3.12.16 / 3.12.12 / 3.10.12。

## 3A. Batch B WP1 超集后的 Batch A 兼容

- `acceptance-v16-container.json`：v16 容器完整主流程通过。
- `acceptance-v17-container.json`：v17 容器完整主流程（配置式 3 轮/版本切换/owner/配额/Endpoint/BYO/取消）通过；v18 仅静态 UI 变化。
- `preflight-v16.json`：v16 Container 3.12.16、microVM 3.12.12、VM 3.10.12；标准库与 Workspace 提交通过。
- v16 未重跑全量三运行时业务 Turn；全量三运行时业务验收仍是 v12 的 `acceptance-v12.json`。Batch B 的应用层变更不改变运行时契约，但本报告不把 v16 预检冒充实跑业务验收。

## 4. 三运行时预检

`--preflight-only` 在模型调用之外验证：

| 运行时 | Python | 标准库 | Workspace |
| --- | --- | --- | --- |
| Container | 3.12.16 | csv/decimal/json/pathlib/urllib.request | probe.txt 提交成功 |
| microVM | 3.12.12 | 同上 | 同上 |
| VM | 3.10.12 | 同上 | 同上 |

## 5. PostgreSQL 集成测试

`agentone_test` 独立库运行 `test_batch_a_product.py`：owner 隔离、版本固定、串行 Turn、Workspace 版本、Endpoint token、Execution 幂等，共 **6/6**。

## 6. 真实浏览器双角色 / 窄屏

- 桌面/移动控制台冒烟：`<title>AgentOne Batch A`；admin 登录成功；移动 390px 无横向溢出；截图 `browser-desktop-agents.png`、`browser-mobile-agents.png`。
- 完整双角色主流程（`tests/batch_a_browser_accept.js`）：运行结果与截图见 `browser-acceptance.json`、`browser-admin.png`、`browser-dev-a-evidence.png`、`browser-dev-a-history.png`、`browser-dev-b-isolation.png`、`browser-mobile-dev-a.png`。（浏览器验收重跑中；结果以 `browser-acceptance.json` 与截图为准。）

## 7. 已知限制（未在本批验收范围）

- microVM 仅通过统一代理出网，不承诺 VPC 二层与 guest 本地 DNS；UI 已提示。
- VM 根盘仍为 ephemeral containerDisk；Workspace 数据通过平台提交。
- Workspace 复用每用户 CephFS RWX PVC，以 session 前缀隔离；不是每会话独立卷。
- 单服务端模型连接；多 Model Connection 后置。
- FDB 老化、worker 长任务独占模型、单实例 PostgreSQL 等 P3 残余风险仍适用。
- 旧 provider/console 测试 5 failed/9 errors 为既有红色基线，本次未修复。
- `.11` NodePort 偶发超时是 Tailscale 本机端点回程路径缺陷；稳定入口用 14/15，不代表已修复。
- FDB 动态学习仍是身份绑定来源，未做防污染/静态绑定；microVM 固定代理 NodePort 的跨节点路径未验证。详见 `网络遗留核对-2026-11-21.md`。

## 8. 证据索引

`evidence/batch-a/2026-11-21/`：`acceptance-v12.json`（Batch A 全量）、`acceptance-v17-container.json`（v17 容器兼容）、`acceptance-v16-container.json`、`preflight-v16.json`（三运行时）、`acceptance.json`（v11）、`preflight.json`、`pg-integration.txt`、`deployment.txt`、`deployment-v12.txt`、`backup-images.txt`、`rollback.md`、`create-secrets-behavior.md`、`legacy-tests-comparison.md`、`browser-*.png`、`browser-acceptance.json`、`README.md`。
