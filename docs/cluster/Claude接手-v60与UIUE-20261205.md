# Claude 接手：v60 与 UI/UE（2026-12-05）

用户因 Codex 额度接近耗尽，明确要求停止推进并交给 Claude。没有自动启动 Claude 的可用工具，请在同一工作区继续。先读 AGENTS.md、根 README、集群索引、产品基线、12 月 4 日决策记录及本轮实施计划。

## 已确认范围

首期只做 Agent as a Service，保留未来 Session/Worker 演进边界，不建设专属 Session Agent Runtime 或数字员工 Worker。v59 已正式发布，本轮做体验收口；v60 顺序：组件生命周期/影响清单 → 内置沙箱模板 → 外部 MCP 投影。沿用昨天纯文字侧栏，改善功能呈现、表单、生命周期、错误反馈。

## 实际部署（交接时）

- 生产未改，仍是 v59 `sha256:558634f4fbefb2787b8c793d7fbb0c5defa82140d006c777364cffc5308d56fe`。
- 预览刚完成 API/Worker/Reconciler 滚动升级：`v60-preview-20261205-02`，`docker.io/agentone/phase1@sha256:65b41e53a8613c868b5510736aacbc41df2f3670ea9eef34fbb94eae66707809`。预览 ConfigMap 的 AGENTONE_AGENT_IMAGE 已同步，SANDBOX_TEMPLATES、MCP_TOOL_PROJECTION 两开关为 true。
- 升级前已确认无活动 Turn，备份预览数据库 custom dump、三 Deployment 和 ConfigMap 至节点 `/root/agentone-v60-20261205-work/backup-preview-02/`，验证 PGDMP 与 SHA。没有读取或覆盖 Secret。
- 两个候选均已分发并逐摘要校验四节点 .11/.12/.14/.15。候选 01 为 v60 兼容回退镜像 `sha256:406d520a0eedde680ee44597ac295643a69d223e1b57de18aeca0c91d314f287`。不要复用已构建 tag。
- 新预览尚未做真实 API/模型/运行时端到端或登录浏览器验收；不能写成已验收。不要直接升级生产。

## 本地实现（尚未 Git 提交，新文件也尚未暂存）

- 新增 `agentone/component_lifecycle.py`：models/memory-instances/tools/mcp/skills/knowledge 影响清单与生命周期。模型区分当前实际依赖和仅历史引用，历史行保留、删除清凭据；保持旧模型 DELETE 的换绑/关闭会话后删除语义。工具/Memory 的历史/数据引用阻止删除。正常 OFFLINE 与 DISABLED 撤销分离。
- 新增 `sandbox_templates.py`：内置 Code/Browser 模板、不可变版本、Tool Version/Session 引用迁移、容量 revision、下线排空与引用保护。Browser 必须使用 BROWSER_RUNTIME_IMAGE（wp3-v3），不是一次性 BROWSER_TOOL_IMAGE。容量仅存储展示，capacity_applied=false，不驱动池。自定义工具仍仅定义，不能因模板默认获得执行权限。
- 新增 `mcp_projection.py`：目录刷新与只读投影同事务，Agent 绑定固定目录摘要/版本，运行及发布拒绝 MCP_CATALOG_DRIFT；即使关闭投影开关，也继续校验已固定的绑定。仍使用原 mcp_call 路径，旧未固定绑定兼容。外部调用记录新增 tool_version_id，支持工具统计。远端请求前在 owner 锁下复核，调用 key 检查参数/归属。
- `capabilities.py/product.py/api.py/tenancy.py/config.py/model_gateway.py/browser_runtime.py/openapi.py` 接入上述能力。API OpenAPI 标 v60。
- 控制台：七类资源（工具/模型/Memory/技能/知识库/MCP/镜像）的创建表单移入独立对话框，保留原节点/事件，统一 footer 主按钮/取消、必填/字段标签、Escape/Tab 焦点、失败保留输入。组件使用方与操作确认，模板版本/容量管理，MCP 按 server 分组，旧绑定警告和显式刷新；无关草稿保存保留原 MCP 固定版本。自定义 Tool Version 可选模板。
- 新测试：三个 `test_*_pg.py`、`console_resource_contracts.test.cjs`、`tests/support/` 及 `tests/v60_accept.py`。按显式文件清单纳入 Git，不能 git add .，保留其他未跟踪历史资产。

## 验证证据

- 临时虚拟环境 `/private/tmp/agentone-v60-venv`：本地分组 252 passed、162 skipped、15 subtests；数据库跳过不算通过。依赖按当前 Containerfile，pypdf 使用仓库已校验 wheel。
- 完整 PostgreSQL 21 文件分组，全部独立 `agentone_v60_final_jXX_test`：282 passed、14 subtests，无跳过。结果本地 `output/v60-20261205/round3-regression-results.json`，节点同目录 round3-regression-XX.log。早期失败日志保留：首轮 pytest 缺 py 模块，第二轮模型删除新增检查依赖未初始化的知识表，均已修正后完成全轮重跑。
- 完整 PG 冻结包 source-round3.tgz SHA `93a5cafb9746059c224819778b075b8dfdabdb4d64017a1de3255d5d91c2f357`。候选 02 使用 source-round4.tgz，只追加 UI 完善；已逐文件验证后端 .py 与 round3 完全相同。候选源码摘要 `output/v60-20261205/candidate-02-source-hashes.json`，当前本地应用源码全部匹配。
- Node UI 绑定契约（保留固定/显式刷新/选择改变/旧绑定/不修改输入）通过；JS syntax、Python compile、git diff --check 通过。
- 已通过用户登录的 Chrome 查看生产 v59 工具/模型页面；优化后本地合成数据在 Chrome 验证七类创建表单、必填、取消/焦点恢复、错误保留输入、容量保存仍未生效。截图 `output/v60-20261205/before/` 与 `after/`。MCP headers、技能指令与文件等 grid 外字段已经特别修正并复核。非完整无障碍合规验收，也不是新预览真实验收。

## 接下来（先验收预览，再决定生产）

1. 核对预览镜像、Pod 实际源文件摘要及两个开关；健康/就绪不能替代真实链路。
2. 复用 `tests/v59_accept.py` 在预览 API Pod 内创建本轮合成用户/资源并运行候选隔离、真实模型、发布/回退、旧 Session 固定；再运行 `--verify-routing`。夹具必须私有，不能打印或传回凭据。旧脚本可从本地或节点旧源码目录复制进 Pod `/tmp`。
3. 新增 `tests/v60_accept.py` 已传节点 `/root/agentone-v60-20261205-work/v60_accept.py`，尚未执行。它复用本轮 v59 私有 fixture（--fixture），用确定性 BYO 通过工作负载鉴权调用 Code Gateway，验证两 Turn 间 resident counter=1/2、重复 invocation 不重复副作用、模板固定、4 条唯一 invocation、Memory、组件删除保护、关闭 Session 后 Tool Pod 消失。写 public --evidence；它将额外资源写回 v59 fixture 的 agents/sessions 供 cleanup。若脚本断言不符应先核实实际状态，不绕过 ledger/fence/释放守卫。
4. 外部 MCP 尚未对客户真实端点验收；已做独立 PG/替身测试。不要擅自扩出网白名单或调用客户有副作用工具。
5. 使用用户已登录的 Chrome 验证新预览/最终生产页面；不要从生产 Pod 抽管理员令牌到工作站。此前这条页面代理路径被自动审批拒绝，已放弃。改用用户现有 Chrome 会话成功看过生产；浏览器工具只能通过 CUA，不能擅自换 headless Playwright CLI。
6. `v59_accept.py --cleanup` 收尾本轮合成 Session/服务/模型 key/令牌。新 Memory/工具定义已下线，历史引用保留，不清理客户/其他验收数据；需要核对 fixture 记下的 Tool Runtime 消失及无未释放账本任务。
7. 预览通过后才备份生产、用同一已验摘要定向升级并验收。脚本 `output/v60-20261205/deploy_candidate.py`（节点同名）支持 environment，但本次只执行过 preview。先读脚本和 backup rollback.md，不盲跑。
8. 补齐交付记录、UI/UE 审查截图说明、tests/README、集群索引与实际发布状态。README/模板仍保留生产 v59，符合当前事实；生产未升级前不要改成 v60 已发布。

## 回退与边界

加法迁移保留新表列，不把 dump 覆盖业务库。已有 v60 MCP 固定绑定产生后，回退需要 v60 兼容校验；不能简单关闭开关再降级 v59。候选 01/02 后端一致，01 可作为 UI 兼容回退；更深层错误应前向修复或另做明确的数据恢复方案。无节点网络/存储/运行时配置变更，无其他项目命名空间操作。

本机合成页面服务可能仍在 `127.0.0.1:32160`（进程工具 session 39475），可由 `python3 tests/support/console_fixture_server.py` 重启；它没有任何生产凭据或外部调用。不要把合成页面当成真实预览。
