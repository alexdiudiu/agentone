# Batch A 实施进展：Agent 服务最小闭环

日期：2026-11-21
状态：**Batch A v12 全量验收通过；Batch B 已在 v26 完成（WP1/WP2 核心、WP3 BYO Container/固定代码/固定 Browser 工具）。**
依据：`docs/cluster/AgentOne-产品目标与功能基线.md` §9（Batch A 冻结范围）。

## 1. 已实现（代码）

### 产品数据与语义（PostgreSQL）

- `agentone/product.py`：Agent Draft、不可变 Version、Publication、Deployment、Session、Turn、Execution、Session Files/Artifact、Model Connection 引用、Usage、Audit。
- owner 隔离：所有产品查询按 `owner_id`；草稿/版本/发布写路径再次校验 Agent 归属，避免跨 owner 写入。
- 版本固定：Session 创建时固定 `version_id`；Deployment 切换只影响之后的新 Session；旧 Session 保持原版本。
- 执行账本：Turn → `agent_turns` → fenced `ledger_jobs` → `agent_executions`；同一 job 只保留一条 Execution（重试/恢复不重复计费）。
- 会话串行：同一 Session 只允许一个 QUEUED/RUNNING/RECOVERING Turn，避免 Workspace 并发覆盖。
- Turn 终态只写一次：取消后迟到的 worker/恢复写入不能把 CANCELLED 覆盖成 SUCCEEDED。
- 恢复收口：reconciler 在运行时恢复失败时同时把 Turn/Execution 置为 FAILED，避免控制台永久 RUNNING。
- 基础配额：Agent、每 Agent 版本/会话、每会话 Turn/文件/字节。
- 审计：登录外的 draft/version/publication/deployment/session/turn/model 拒绝/管理动作。

### 作者与运行路径

- 配置式 Standard Loop：`agentone/guest_bootstrap.py`，提供 `summarize_csv`/`read_file`/`write_file`，最多 6 轮模型调用，强制写 `report.md`。
- 调试快照：`debug` 创建临时 Version/Deployment/Session，不计入发布版本配额，控制台标注“调试”。
- BYO 单文件 Python：`execute(context, call)`，仅暴露 `model.call`；示例 `agentone/samples/byo_csv_agent.py`。
- 平台模型代理：`POST /api/runtime/model`，provider key 只在 API 进程；guest 使用短期工作负载令牌，按 Execution 计量并限制调用次数。
- 三运行时：Turn 复用 P1/P3 的 Container/Cube/VM 适配器；数据 API 前缀为 `agents/<agent>/sessions/<session>/`；VM/microVM 分别使用 ClusterIP/NodePort 数据入口。
- Workspace：会话级 CephFS 路径，上传/读取/提交/下载/Artifact；每次内容变化生成 per-file version，可按版本列出/下载；单文件 512KB，会话 8MB；`report.md` 标记为 Artifact。

### 控制台与入口

- `/` 与 `/ui` 提供 Batch A 控制台：我的 Agent、草稿/调试、版本、发布、部署、Endpoint、会话/Turn、执行证据、工作文件预览/下载、用量、管理员账户/审计。
- `/legacy` 保留 Phase 1 任务控制台。
- microVM 限制在编辑器中如实提示；模型未配置时显示警告。
- 文件上传限制在 UI/API 一致（512KB），避免静默截断。

### 部署与验收资产

- `deploy/phase1/platform.yaml`：当前镜像 `agentone/phase1:batch-a-v26`；`agentone-model` 为可选 Secret 引用，未配置时 API 仍可启动。
- `deploy/phase1/backup-before-batch-a.sh`：部署前保存旧 Deployment/ConfigMap、镜像引用、Secret 名称、PostgreSQL custom dump 和回退说明，不打印 Secret。
- `deploy/phase1/verify-image.sh`：在每个节点以 `imagePullPolicy=Never` 运行一次不可变镜像，拒绝“只 apply 清单”。
- `deploy/phase1/create-secrets.sh`：已有 DB DSN 默认拒绝覆盖，需 `--update-db-dsn`；已有管理员令牌不轮换。
- `deploy/phase1/create-model-secret.sh`：从环境读取 base_url/model/key，只写 Kubernetes Secret，不打印；已有 Secret 需 `--force` 才覆盖。
- `tests/test_batch_a_product.py`：PostgreSQL 集成测试（owner 隔离、版本固定、串行 Turn、Workspace 文件版本、Endpoint token、Execution 幂等）；仅在 `LEDGER_DSN` 指向 `*_test` 库时运行。
- `tests/run_batch_a_pg_tests.sh`：在 API Pod 内针对 `agentone_test` 独立库运行上述集成测试。
- `tests/batch_a_accept.py`：针对已部署集群的端到端验收脚本；`--preflight-only` 可在没有模型凭据时先验证三运行时 Python/标准库/Workspace。

## 2. 验收结果与残余限制

| 项 | 状态 | 说明 |
| --- | --- | --- |
| 镜像构建与四节点导入 | **已完成** | `agentone/phase1:batch-a-v21` 构建、四节点导入，`verify-image.sh` 4/4 通过 |
| 部署前备份/回退 | **已执行** | `/root/agentone-backups/20261121-131800`；迁移为增量，回退优先恢复旧 Deployment/ConfigMap，数据库只恢复到新库验证 |
| 镜像分发校验 | **已通过** | v12 四节点 4/4 |
| 三运行时 Python 预检 | **已通过** | container 3.12.16 / microVM 3.12.12 / VM 3.10.12；csv/decimal/json/pathlib/urllib 与 Workspace 提交通过；`evidence/batch-a/2026-11-21/preflight.json` |
| 模型 Secret | **已配置** | DeepSeek Anthropic 兼容端点；key 仅在 `agentone-model` Secret，未打印；单次调用 `end_turn` 通过 |
| 集群端到端验收 | **通过** | `tests/batch_a_accept.py`；`acceptance-v12.json` 全部 ok=true |
| 真实浏览器/窄屏证据 | **通过** | `tests/batch_a_browser_accept.js` exit 0；A 配置式 3 轮、B BYO、owner 隔离、390px 无溢出 |
| PostgreSQL 集成测试 | **6/6 通过** | `agentone_test` 独立库；`evidence/batch-a/2026-11-21/pg-integration.txt` |
| microVM Python 运行时 | **已通过** | microVM Python 3.12.12，标准库与 Workspace 提交通过 |
| VM 根盘持久化 | 不在本批 | VM 仍为 ephemeral containerDisk；数据盘通过 Workspace 提交回平台 |
| Workspace 历史版本 | 已实现（最小闭环） | 每次内容变化生成 file version（同内容不重复），保留 sha/bytes/session revision；`GET .../files/{name}/versions` 与按版本下载；单文件上限 100 个版本 |
| Workspace 卷粒度 | 部分 | 复用每用户 CephFS RWX PVC，按 `agents/<agent>/sessions/<session>/` 前缀做会话隔离；不是每会话独立卷 |
| Model Connection 多连接 | 部分 | 数据表/草稿字段已预留；Batch A 使用单个服务端模型连接（环境/Secret） |

## 3. 现场执行命令（已执行记录）

```bash
# 节点侧
cd /root/agentone-build
./deploy/phase1/backup-before-batch-a.sh
./deploy/phase1/build-image.sh agentone/phase1:batch-a-v21
# 其余三节点导入 tar + tag；控制节点校验每个节点本地镜像
./deploy/phase1/verify-image.sh agentone/phase1:batch-a-v21

kubectl apply -f deploy/phase1/platform.yaml
AGENTONE_MODEL_BASE_URL=... AGENTONE_MODEL_NAME=... AGENTONE_MODEL_KEY=... \
  ./deploy/phase1/create-model-secret.sh
./deploy/phase1/create-secrets.sh
kubectl -n agentone-system rollout restart deploy/agentone-api \
  deploy/agentone-worker deploy/agentone-reconciler
kubectl -n agentone-system rollout status deploy/agentone-api

# 工作站侧：先做运行时预检（不需要模型）
AGENTONE_ADMIN_TOKEN_FILE=/root/agentone-phase1/admin-token \
  ./tests/batch_a_accept.py --base-url http://172.16.3.14:30088 \
  --runtimes container,cube,vm --preflight-only

# 再跑完整验收
AGENTONE_ADMIN_TOKEN_FILE=/root/agentone-phase1/admin-token \
  ./tests/batch_a_accept.py --base-url http://172.16.3.14:30088 \
  --evidence evidence/batch-a/2026-11-21/acceptance.json

# 独立测试库 PostgreSQL 集成测试
./tests/run_batch_a_pg_tests.sh
```

## 4. 判定口径

Batch A 只代表“主闭环完成”，不代表旧版全部能力恢复，也不代表准商用。以下能力仍不在本批：MCP/Browser/代码子沙箱/知识/Skills/长期 Memory、多租户 IAM/SSO、计费、HA/多区域、用户 VPC 自助页面。

## 5. 浏览器验收步骤（待现场执行）

1. 打开 `http://<管理IP>:30088/`，用管理员令牌登录；顶部显示模型连接状态。
2. 管理员“管理”页创建两个 developer 账户，分别用返回令牌登录；确认彼此 Agent/会话不可见。
3. 开发者 A：Agents → 创建 Container Agent → 编辑 → 配置式 → 填写系统指令 → 保存草稿 → 调试；会话中发送一句话，确认执行证据可展开。
4. 发布当前草稿为版本，发布（ONLINE），选择“用于部署”，填写服务名部署；记录一次性 Endpoint token。
5. 会话与执行 → 新建会话 → 上传 `data.csv`（≤512KB）→ 连续发送 3 轮；打开执行证据确认 version/job/runtime；下载 `report.md`（Artifact），并用“历史”查看/下载任一版本。
6. 修改指令 → 发布 v2 → 在服务行切换版本；旧会话仍显示 v1，新会话显示 v2。
7. 开发者 B：载入 BYO 示例 → 保存/发布/部署 → 上传 CSV → 发送一轮 → 下载 report。
8. 取消：用一个 BYO `time.sleep` 的 Agent 启动 Turn，点击会话“关闭会话”或接口取消，确认 CANCELLED；重启 worker/控制面后确认无残留运行中 Turn。
9. 对同一 Agent 分别选择 Container/microVM/VM 发布并跑一轮；microVM 必须显示代理-only 限制，数据 API/Workspace/凭证续期路径可用。
10. 管理员查看账户与审计；确认不能打开 owner 私有会话内容。

## 6. 模型协议与配置入口（第 5 步）

当前平台模型代理**只支持 Anthropic Messages 协议**，不是 OpenAI Chat Completions：

- 请求：`POST {AGENTONE_MODEL_BASE_URL}/v1/messages`
- 头：`x-api-key: <key>`、`anthropic-version: 2023-06-01`、`Content-Type: application/json`
- 体：`model`、`max_tokens`、`messages`、可选 `system`/`tools`（工具使用 `input_schema`）
- 返回：`content[]` 中允许 `text`/`tool_use`；使用量为 `usage.input_tokens/output_tokens`
- 限制：每次 Execution 最多 6 次模型调用，单次 `max_tokens=2048`，超时 60 秒

配置入口：

1. 只写入 Kubernetes Secret `agentone-system/agentone-model`：
   `base_url`（协议根地址，不要带 `/v1`）、`model`、`key`。
2. 用 `deploy/phase1/create-model-secret.sh` 创建；已存在时默认拒绝覆盖，需 `--force` 才轮换。
3. API 从环境变量 `AGENTONE_MODEL_BASE_URL/NAME/KEY` 读取；不会写入数据库、控制台或仓库。
4. 若 API 不能直连 provider，设置 ConfigMap `AGENTONE_MODEL_PROXY` 为统一出口代理，并在
   `agentone-system/agentone-egress-proxy` 允许列表加入 provider 域名，随后重启 API。

若你的模型网关是 OpenAI 兼容协议而非 Anthropic Messages，需要单独适配器；本批不把它当作已支持能力。请确认实际协议后再进行真实验收。
