# 测试入口：当前集群与历史单机分开

## 当前集群

运行目录为仓库根目录。使用独立虚拟环境，集群运行依赖以 `deploy/phase1/Containerfile` 为准（pg8000、cubesandbox、kubernetes 的固定版本）；本地测试另需 pytest。旧 `provider/requirements.txt` 服务于旧单机，不是当前平台的依赖清单。

```bash
# 无数据库、无集群操作；脚本清除继承的 LEDGER_DSN
bash tests/run-current-tests.sh local

# 已私密配置 LEDGER_DSN 后，仅对独立 *_test 库运行
bash tests/run-current-tests.sh postgres
```

本地组包含账本/恢复守卫，数据库用例会明确跳过；跳过不算数据库验收通过。
PostgreSQL 组会修改或重建测试表，必须使用与业务库隔离的专用库，不得指向 agentone。
各用例在修改前查询实际库名并验证 `_test` 后缀；不要绕过该保护。
控制节点另可运行 `bash tests/run_batch_a_pg_tests.sh`，它仅运行 Batch A 产品组，不能代替全部数据库组。

## v71 运行时接管与凭据换发（2026-12-23）

- `tests/test_loop_runtime.py`（local）：Guest 对 Cube 私有目录多 fence 凭据、
  显式 409 fence 冲突有界等待、VM 证明通道、成功请求不重发、Cube 控制面
  凭据绑定/单调写入与池 Pod 心跳不误删。
- `tests/test_runtime_rekey_contract.py`（local）：换发 token 保留租户/Job/
  应用/服务范围与 fence、运行证明绑定、`/api/runtime/rekey` 与
  `/api/runtime/pool/credential` 只接受证明/池 token、BYO 挂载与示例客户端
  换发/去重/旧客户端安全失败、VM cloud-init 证明。
- 独立 PostgreSQL：`test_v42_concurrency.py` 新增 Cube 池 CLAIMED 释放后
  RETIRED、非默认租户池命中、特权 Job 查询；`test_container_pool.py` 新增
  池凭据归属与 `pod_state`/`touch` 心跳检查。DSN 未配置时的跳过不算通过。

## v71 Container 池 Runner 身份隔离（2026-12-24）

- `tests/test_container_pool.py`（local + 独立 PostgreSQL）：Runner 首次注册
  签发独立 token、共享 token 不能覆盖已注册条目、双 Runner 的分配/凭据/完成
  HTTP 隔离正反例、拒绝后 B 条目与账本不变、身份文件私有持久化。
- `tests/container_pool_runner_isolation.py`：仅在独立 `*_test` 数据库运行；
  启动真实 API Handler 与两个合成 Runner，输出仅含脱敏标签与状态结论。
  运行：`LEDGER_DSN=... python tests/container_pool_runner_isolation.py`。

## 控制台 v8 UI/UX 重构（2026-12-24）

- `tests/console_v8_ui_accept.cjs`（本地真实浏览器 + 全拦截模拟 API）：校验 v8 外壳
  与视觉变量（184px 侧栏、58px 顶栏、主题色/底色）、概览真实口径、Runtime 列表
  运行载体筛选与分页、创建页分组、Runtime 详情 Tab/在线测试弹窗、Loop 审批策略
  层/版本/原因展示以及 390px 窄屏表格局部滚动；需 Playwright Core 与 Chromium，
  可通过 `PLAYWRIGHT_MODULE`、`PLAYWRIGHT_CHROMIUM_EXECUTABLE` 指定。
- `tests/resource_lifecycle_ui_accept.cjs` 同步 v8 侧边栏宽度断言（184px），并继续
  覆盖详情 Tab 持久化、回退/历史发布、读取失败状态、生命周期弹窗与取消边界。
- 真实预览浏览器验收脚本与原始记录在 `output/v73-console-v8/`（不随本地组自动
  执行：需要预览入口、隔离租户与 SSH 隧道，执行后按报告清理测试资源）。
- v73.1 补充：`tests/test_account_password.py` 校验口令哈希，`tests/test_policy.py`
  增加按智能体/Runtime/外部应用/协议作用域匹配，`tests/test_tenant_members.py`
  增加口令登录、租户初始管理员与密码重置；`tests/console_v8_ui_accept.cjs`
  增加创建页对齐、Harness 去模板/按钮间距、策略规则编辑器（含 Runtime 条件）、
  租户成员创建与账密登录界面校验。
- v73.2 策略中心第一阶段：`tests/test_policy.py` 增加绑定目标匹配与基线/资源策略
  最严合并用例；`tests/test_policy_pg.py` 增加策略集、版本、绑定、固定版本、回切与
  已绑定删除保护用例；`tests/console_v8_ui_accept.cjs` 增加策略集创建与 Runtime
  绑定界面校验。
- v73.3 策略中心第二阶段：`tests/test_policy.py` 增加 `include_trace` 命中轨迹断言；
  `tests/test_policy_pg.py` 增加 `current_binding`、策略集信息编辑与 explain 轨迹；
  `tests/console_v8_ui_accept.cjs` 增加策略集“编辑信息”与“生效策略查询”预览断言。
- v73.5 真实链路验收：`output/v73-policy-chain/accept_policy_chain.py` 在预览上执行真实
  外部 MCP、真实模型 Turn、Tool/App 资源策略与审批拒绝验收（需临时启用预览外部 MCP
  与测试 MCP 服务，脚本不随本地组自动执行，验收后恢复配置并清理资源）。
- v73.4 策略中心第三阶段：`tests/test_policy.py` 增加 MCP `target_detail` 匹配；
  `tests/test_policy_pg.py` 增加 owner 过滤、MCP 工具级/服务级并存绑定与 owner 作用域决策；
  `tests/console_v8_ui_accept.cjs` 增加 MCP 工具级绑定 UI/请求体校验；真实预览验收
  覆盖构建者成员自助创建策略集并绑定个人工作空间。
- v73.19 会话加载优化：新增 `tests/test_api_keepalive.py`（HTTP/1.1 连接复用）；`tests/console_session_ui.test.cjs` 增加响应体超时读取与路由序号契约断言；预览/生产验证见 `output/v73.19/` 与 [v73.19 预览验收](../docs/cluster/v73.19-会话加载优化与连接复用-预览验收-20261228.md)。
- v73.18 MCP Schema 与会话界面：新增 `tests/test_ops_mcp_schema.py`（`get_pod_logs` Schema 描述与 Deployment 名误传回退）与 `tests/console_session_ui.test.cjs`（多行 textarea、历史轮次折叠、蓝灰输入聚焦样式）；`tests/console_v8_ui_accept.cjs` 增加会话页面真实浏览器断言。预览/生产验证见 `output/v73.18/` 与 [v73.18 预览验收](../docs/cluster/v73.18-MCP-Schema与会话界面修复-预览验收-20261228.md)。
- v73.17 MCP 工具原生投影：`tests/test_loop_runtime.py` 覆盖绑定契约、稳定函数名、原生/兼容调用、路由与子代理可见性、未绑定拒绝、step 事件和 Schema 预算。`tests/test_mcp_external.py` 覆盖选中外部工具与内置 Schema 规范化。本地组、真实 qwen 与 MCP 预览链路和 DeepSeek 待验状态见 [v73.17 预览验收](../docs/cluster/v73.17-MCP工具原生投影-预览验收-20261228.md)。
- v73.16 上下文预算与压缩：`tests/test_model_provider.py` 增加 token budget、HTTP 400 正文与 context 重试；`tests/test_model_gateway.py` 增加连接上下文元数据校验；`tests/test_loop_runtime.py` 增加历史压缩与工具结果截断；预览真实 qwen 调用/压缩/UI 验收与生产验证见 `output/v73.16/`。
- v73.15 Loop 通用化：`tests/test_loop_runtime.py` 增加无报告强制、默认通用提示词、`workspace_mode` 工具控制与显式 `write_file` 产物用例；`tests/test_loop_modes.py` 增加 `workspace_mode` 校验；预览 Pod 内验收见 `output/v73.15/`。
- v73.13 + v73.14 限制解禁与配额中心：新增 `tests/test_limits.py`（平台默认 < 平台覆盖 < 租户覆盖优先级、视图/范围/回退）；`tests/test_loop_runtime.py` 增加 Guest 文件上限可配、`read_file` offset/truncated 与工具错误透传；`tests/test_batch_a_validation.py` 更新 BYO 新默认上限；`tests/console_v8_ui_accept.cjs` 增加租户运行限制保存断言。预览 API/UI/Pod 内验收与证据见 `output/v73.14/`。
- v73.12 模型输出上限修复：`tests/test_model_provider.py` 增加模型输出上限配置断言与截断标记；`tests/test_model_gateway.py` 流式截断标记；`tests/test_loop_runtime.py` 参数化覆盖普通无效与截断参数两类 Guest 重试提示；预览/生产 Pod 内验收与证据见 `output/v73.12/`。
- v73.11 模型工具参数容错：`tests/test_model_provider.py` 增加参数修复形态、截断字符串不伪造、畸形参数标记与空对象工具用例；`tests/test_model_gateway.py` 增加流式截断参数标记；`tests/test_loop_runtime.py` 增加 Guest 无效工具重试且不执行用例；`tests/test_v59_governance_pg.py` 增加 `model tool arguments invalid` 归入 `MODEL` 断言；预览/生产 Pod 内验收与证据见 `output/v73.11/`。
- v73.10 预览修复：知识库按 Base 绑定与文档版本快照（`knowledge_base_ids`）、
  `MAX_KNOWLEDGE_BINDINGS=100`/`MAX_KNOWLEDGE_BASES=10`、ingestion 进度字段与批更新；
  预览 API/UI 验收见 `output/v73.10/evidence-preview-01/`。
- v73.8/v73.9 预览修复：`tests/test_model_gateway.py` 新增可配置流限制与长流测试；
  `tests/test_cluster_resource_lifecycle.py` 增加 OFFLINE 关闭空闲会话/释放 Memory、
  `active_runtime_instances` 活动实例查询测试；预览真实浏览器验收见
  `output/v73.8/` 与 `output/v73.9/`（流上限、知识库页签、产物合并、运行实例/版本选择）。
- v73.7 知识库向量化超时修复与 GPU Embedder：`tests/test_model_gateway.py` 新增超时错误文案测试；
  `tests/test_knowledge_index.py` 更新 ingestion SQL 列/值计数校验以覆盖 `tenant_id`；
  配置新增 `MODEL_EMBED_TIMEOUT_SECONDS`（默认 240）与 `KNOWLEDGE_EMBED_BATCH_SIZE`（默认 4）；
  预览实测 14 块文档索引 READY（CPU ~103s），修复多租户 `knowledge_ingestions/knowledge_chunks`
  的 `tenant_id` RLS 写入；生产候选 18 已发布；修复 ecm0001 旧 GPU 分配 ID 后，vllm/embedder
  均在 ecm0001 GPU 运行，生产 5 篇文档 READY（53 块），GPU 热向量化 14 块约 1–2s。
- v73.6 模型来源平台管理：`tests/test_model_gateway.py` 新增 `ModelOriginTests`
  （Origin 归一、拒绝不安全外部地址、未批准来源可操作错误文案）；
  `tests/test_batch_a_product.py` 新增 `test_model_origins_platform_managed_allowlist`
  （内置受保护来源、批准来源建连、未批准拒绝、引用阻止停用/删除、停用隐藏/恢复/删除）；
  预览真实浏览器验收脚本 `output/v73-console-v8/model_origins_browser_accept.cjs`
  覆盖平台管理员来源管理、租户仅选已批准来源、内置/引用保护与 API 边界（27 项通过，
  验收后清理测试资源与 fixture）。

## v72.4 最小版用量对账（2026-12-24）

- `tests/test_usage_reconciliation.py`（local）：turn 入队用量事件键
  `turn:<turn_id>`、崩溃后重放补齐缺失用量且带同一键、模型用量事件键与
  session 租户传递、同一请求 primary/backup 事件键分离及无请求 ID 时逐次
  调用独立键。
- `tests/test_usage_reconciliation_pg.py`（独立 PostgreSQL）：turn 挂接 Job
  后崩溃缺失用量在重放时补记且只记一次；并发同事件写入收敛为一条；同一
  Job 下独立第二次模型消费正常计入；primary 失败/backup 成功分别记录；
  历史 NULL `event_key` 行兼容且不被重复补记；跨租户显式归属与同键隔离；
  租户/服务汇总及模型按连接汇总核对。

## v72.3 多租户公平调度（2026-12-24）

- `tests/test_tenant_scheduler.py`（local）：有效租户限额（平台天花板 + 租户
  覆盖）、运行时 kind、租户选择器（跳过限额租户、active 低优先、LRU、队头年龄、
  控制任务不被运行时限额阻塞）。
- `tests/test_tenant_scheduler_pg.py`（独立 PostgreSQL）：并发公平领取不超限、
  租户内 FIFO/LRU、低流量租户在高流量未满额时优先、release pending/
  RECOVERING/adopt/retry 槽位不重复、Worker.handle 超限提前 defer 且无
  effect/runtime、Container assign 与 Cube claim 限额、服务准入与有效租户限额
  一致、租户配额 inflight_limit 存储校验；`test_container_pool.py` 增补
  READY 条目 `last_assigned_at` 轮转。
- 预览验收：候选 03 上完成 Container/Cube ×（租户限额、低流量机会、停流后
  容量再分配）真实合成 BYO turn，输出见 `output/v72.3-tenant-fair/evidence-03/`。

## v72.2 Cube 预热池自动扩缩（2026-12-24）

- `tests/test_cube_pool_autoscaler.py`（local）：池规格/模板/网络指纹隔离、
  静态模式保持、按规格模板取指纹、CubeRuntime 网络与池 metadata/重复发现。
- `tests/test_cube_pool_autoscale_pg.py`（独立 PostgreSQL）：跨租户 Cube
  队列 sizer 与同名 Container 目标隔离、双池自动扩容与归属、缩容延迟/上下限/
  CLAIMED 保护、创建超时（已创建/未创建/重复）、删除超时（删除前/后）、失效
  目标、控制器重启收敛、崩溃后未知创建核对与 claim/回收并发互斥。
- `tests/cube_pool_autoscale_isolation.py`：仅在独立 `*_test` 数据库运行，
  使用真实 ledger/CubePoolManager 与可注入超时的假 Cube 适配器，验证规格隔离、
  创建/删除超时重试、无重复/无误删/无虚假释放与失效目标。运行：
  `LEDGER_DSN=... python tests/cube_pool_autoscale_isolation.py`。

## v72.1 Container 预热池自动扩缩（2026-12-24）

- `tests/test_pool_autoscaler.py`（local）：目标 clamp、缺失/过期目标不动作、
  扩容、缩容延迟、在途 CLAIMED 保护、原子 drain、控制器重启与 API 失败重试、
  重复 profile 与 Kubernetes 适配器映射。
- `tests/test_container_pool.py`（独立 PostgreSQL）：`pool_targets.draining`
  drain 门禁、条目 RETIRED 回收、跨租户队列 sizer 回归、控制器与双 profile 扩缩。
- `tests/container_pool_autoscale_isolation.py`：仅在独立 `*_test` 数据库运行，
  使用真实 ledger/ContainerPool/sizer 与假 Deployment/Pod scaler 验证完整扩缩、
  缩容保护、重启与异常恢复。运行：`LEDGER_DSN=... python tests/container_pool_autoscale_isolation.py`。

## v68.2 Loop 运行预算

`tests/test_loop_budget_pg.py` 随 postgres 分组运行，验证模型与工具调用并发重试、参数冲突、旧 fence、超额终态、运行时长到期后的资源释放，以及暂停、预算继承、并发恢复和取消后的续跑拒绝。用全新的独立 PostgreSQL 实例运行该组时，先创建 `agentone_app` 角色，让测试的数据库名检查可以切换角色。随后由 schema 初始化配置权限。测试连接指向独立 `*_test` 库。

## v68.1 Loop 启动审批

`tests/test_loop_policy_pg.py` 随 postgres 分组运行，覆盖拒绝、等待释放领取、策略版本变更、重复批准、取消及过期。使用独立 `*_test` 数据库。

## v65 控制台租户（2026-12-14）

- `tests/test_v65_tenant_console.py` 随 local 组运行：平台管理员可管理全部租户，租户管理员仅限自身租户，普通成员无管理权限。
- `tests/test_tenant_session.py` 随 local 组运行：租户会话令牌的签名、过期、篡改与 workload 类型隔离。
- `tests/test_tenant_members.py` 随 postgres 组运行：租户管理员角色不授予平台角色、按用户名邀请/移除成员、最后一名管理员保护、主租户回落 default。
- 控制节点可运行 `bash tests/run_v65_console_pg_tests.sh [源包路径] [测试库名]`：在预览 worker Pod 内用独立 `agentone_v65_console_<日期>_test` 库执行上述 PG 组与 v65 PG 组；退出时删除测试库和 Pod 临时文件，不打印 DSN。

## v48–v54 评审整改回归

- `test_review_security.py` 随 local 组运行：SSRF 端口/网段、重定向、镜像目录仓库绑定、子代理 invocation 与工具授权、ZIP/DOCX 解压边界、知识上传清理、默认知识库 ID、技能半成品与导出一致性。
- `test_review_pg.py` 随 postgres 组运行：两名管理员并发降权只允许一笔成功、应用事务使用非超级用户角色；必须指向独立 `*_test` 库。
- `resource_lifecycle_ui_accept.cjs` 已迁移到新“技能”页面，保留下线/恢复/引用拒绝/安全删除、取消不写入、会话关闭与窄屏断言。

## 资源生命周期补齐

- `test_cluster_resource_lifecycle.py`：本地 API 认证/owner/旧 DELETE 入口守卫与事务失败边界；独立 PostgreSQL 部分覆盖下线/恢复、应用撤销、引用保护、固定能力保留、资源释放守卫与会话关闭。两部分分别随 local/postgres 分组运行。DSN 未配置的跳过不算数据库验证。
- PostgreSQL 组同时包含本次涉及的 `test_batch_c_capabilities.py`。知识删除改为先下线并检查引用。
- `resource_lifecycle_ui_accept.cjs`：本地真实浏览器、完全拦截的模拟 API；验证弹窗取消不写入、各类资源操作、引用拒绝提示、应用停用控件、关闭会话及窄屏。使用现有 Playwright 模块，可通过 `PLAYWRIGHT_MODULE`、`PLAYWRIGHT_CHROMIUM_EXECUTABLE` 指定本机安装。运行 `node tests/resource_lifecycle_ui_accept.cjs`，输出在 `output/playwright/resource-lifecycle-20261123/`，不连接集群。

## 应用体验浏览器回归

在仓库根目录运行 `node tests/experience_ui_accept.cjs`。需要 Playwright Core 和 Chromium，可通过 `PLAYWRIGHT_MODULE` 与 `PLAYWRIGHT_CHROMIUM_EXECUTABLE` 指定本机安装。脚本在 390px 宽度使用实际前端资源，拦截全部网页请求，覆盖托管页与跨站 Widget 的短期凭据、引用纯文本展示、发送、停止回复及恢复发送。集群端到端验收另行记录。

Memory 提案界面可用同样环境运行 `node tests/memory_proposals_ui_accept.cjs`，覆盖 390px 更新来源、删除提案接受/拒绝和内容转义，全部 API 使用模拟数据。

## 现场端到端与浏览器

这些脚本会创建任务、用户、网络、资源，部分会暂停节点组件，不能作为本地单测自动执行：

- `batch_a_accept.py`：Batch A API/三运行时，`--preflight-only` 为运行时预检，仍会创建真实资源。
- `batch_a_browser_accept.js`：真实浏览器双角色/窄屏，需要可访问入口和私密测试凭据。
- `batch_a_worker_recovery.py`：慢 BYO Turn + 删除 worker Pod，验证账本/产品/运行时收敛与不重复产物/用量。
- `batch_b_accept.py`：应用凭据、最终用户签名、跨应用/跨用户 Session/Workspace 隔离与真实 Turn。
- `run_batch_b_pg_tests.sh`：在 API Pod 内对 `agentone_test` 运行 Batch B WP1/WP2 集成测试，使用当前工作区代码但不部署。
- `batch_c_accept.py`：BYO Agent 真实能力闭环（Memory/Skill/Knowledge/固定 MCP）。
- `batch_d_accept.py`：WP3 BYO Container 镜像契约、真实 Turn/Artifact、release、运行中取消与清理。
- `batch_d_code_tool.py`：WP3 固定代码工具真实运行、沙箱字段、取消与 Pod 清理。
- `batch_d_code_model.py`：真实模型经标准 Loop 调用 `code_run`，验证授权、结果回传、report 与工具 Job。
- `batch_d_browser_tool.py`：Browser 固定镜像/目标 allowlist/内部+外部真实导航/截图下载目录/取消与清理。
- `batch_d_browser_model.py`：真实模型经标准 Loop 调用 `browser_open`。
- `batch_b_browser_accept.js`：Playwright 真实浏览器控制台 + 双应用参考客户端、文件/Memory/版本固定/移动端。
- `console_productization_accept.js`：新控制台真实浏览器主流程（智能体版本→服务修订→会话→客户应用凭据），需要 admin token。
- `batch_a_worker_recovery.py`：慢 BYO Turn 运行中删除 worker，验证失败/释放/无重复产物与用量。
- `batch_b_tool_recovery.py`：代码工具运行中删除 worker，验证 Job/释放/Pod 收敛。
- `batch_b_revocation.py`：应用 Turn 运行中撤销凭据 + 取消，验证 401/终态/释放/无未提交产物。
- `tests/test_batch_c_capabilities.py`：WP2 PostgreSQL 集成测试（Memory CAS/隔离、Skills 版本、Knowledge 可见性、真实 MCP）。
- `p3_accept.py`、`p3_hardening_accept.py`、`p3_spoof.py`、`p3_files_credentials.py`：网络、身份和数据授权。
- `p3_drill*.sh`：故障演练，须先阅读脚本并确认现场和恢复路径。
- `netd_linux_acceptance.py`：仅隔离 Linux 网络命名空间；不得直接操作宿主业务链路。

操作参数见 [平台部署说明](../deploy/phase1/README.md)，测试记录见 [Batch A 报告](../docs/cluster/BatchA-验收报告.md) 与 [P3 报告](../docs/cluster/P3-验收报告.md)。测试后记录并回收本轮资源，不删除他人/历史资源。

P3 drill/hardening 脚本使用已配置的 SSH 密钥和已核验的 known_hosts；启动前检查 SSH，缺少访问能力就退出。不要恢复硬编码密码或关闭主机密钥校验。脚本本身仍是会影响现场的演练，不因通过 SSH 预检而自动获得执行授权。

## 历史兼容与复用测试

`tests/` 其余 Provider/Console 模块与 `validation/v04_tests.py`、`validation/ui/` 属于旧版兼容/复用验证，仍有价值，不删除。
按具体复用模块运行；不能把旧版 594 项回归数量当成集群通过数量，也不能用当前本地组替代旧功能恢复验收。

旧版已报告的 5 failed/9 errors 为特定环境的历史对照，不是永久豁免：修改相关模块后应重新比较基线，并报告新回归。无差别运行整个 tests 目录会混合两代环境依赖，结果必须按组解释。

新增 Batch B 测试时同步维护分组入口和验收范围；不要通过改默认 pytest 收集来静默隐藏旧测试。
参考客户端在 `examples/batch_b_customer_app/`；演示登录不是生产账户系统。

## 镜像目录与治理

- `test_images.py`：本地校验名称/摘要/签名 token；独立 PostgreSQL 覆盖仓库 Owner 隔离与唯一性、digest 去重、配额、扫描通过才能批准、部署门禁、capture 默认关闭、凭据签发/撤销/过期。真实 registry push/pull 与 TLS/token 代理尚未接入。

## 两轨 Memory 检索与作用域 TTL

- `test_memory_retrieval.py` 随 local 分组运行单元部分（分词、精确 key 边界、RRF 排序来源、Embedding/向量故障降级、阈值与 revision/hash 拒绝、并发删除后复读、预算整条保留）；配置 `LEDGER_DSN` 后随 postgres 分组运行真实 PostgreSQL 部分，覆盖 pg8000 数组参数、应用/最终用户/session/实例的 NULL 精确隔离、过期与删除排除、语义命中按 PG 当前状态复读，以及 session 事实默认 7 天 TTL、long_term 无默认 TTL、更新生成的新候选同样带 TTL 且不追溯改写既有期限。跳过不算数据库验收。
- `MIN_SEMANTIC_SCORE=0.35` 是当前 BGE-M3 平台策略常量，不是冲突阈值；语义不可用时保留词法结果，空查询直接返回空。
- `memory_generation_migrate.py` 为显式预览运维入口：`build --collection` 重建影子集合、`verify` 校验覆盖率、`activate` 原子切换 PG 指针、`status` 查看代际；`delete` 必须重复集合名且拒绝当前配置/活动集合。
- 近似冲突策略：候选列表在同一精确作用域内与 ACTIVE 事实做词法 Jaccard（`NEAR_DUPLICATE_THRESHOLD=0.85`），只附加 `near_duplicate_of`/`near_duplicate_score` 供审核参考，不自动合并、不自动晋升、不改写事实；显式 `supersedes` 的更新提案不重复标记。该策略不替代语义相似度分析。

## 流式、上传与启动性能续做

- `test_session_stream.py` 随 local 分组运行，验证 SSE 游标、撤销、跨用户订阅与关闭流式后的轮询回退。
- `streaming_preview_fixture.py`、`streaming_preview_browser.cjs`、`streaming_widget_preview_browser.cjs` 和 `upload_preview_browser.cjs` 为显式真实预览验收入口，使用节点私有合成 fixture。Widget 功能关闭用例会把 `uploads` 置假，上传用例前先重跑 `/root/agentone-build-v46-upload-20261129-01/refresh-fixture.py`。会创建合成资源、发送真实模型请求或上传文件，按本轮授权执行并记录资源回收。浏览器通过 SSH 转发访问实际预览，跨 origin 本地测试宿主需要 Chrome 本地网络访问权限。
- `performance_baseline.py` 使用私有 token 文件，在指定运行时创建 BYO 无模型基线资源。新增原始执行事件、分段耗时、资源 ID 和成功样本中位数。v47 先比较同一固定候选、相同缓存条件与并发档位；少量样本保留为观测数据。测试后按资源 ID 下线合成服务并确认账本释放。
- `test_v42_concurrency.py` 的独立 PostgreSQL 回归增加过期事实维护、实际向量对账的 revision 保护、事件重放、暂存引用/清理及存储盘点用例。外部对象存储在该组使用替身，真实 RGW 另由预览验收覆盖。

- `warm_pool_preview_accept.py` 显式在启用容量 1 的预览 API Pod 运行，使用两个合成 owner 验证并发命中/冷回落、guest 私有标记隔离、一次性领取和释放。
- `warm_pool_recovery_preview_accept.py capture|verify --receipt <path>` 记录空闲实例并验证控制器重启或关闭开关后的账本释放和实际消失；中间运维动作由部署流程执行，脚本不改账本终态或直接删除资源。

## v59 回退与控制台整理

- `test_release_tickets_pg.py` 的本地部分验证历史模型/Memory 引用（含 NULL）传递与过期 generation 拒绝；随 local 组运行。PostgreSQL 部分随 postgres 组运行，增加完整绑定恢复、介入发布和过期回退快照检查。
- `resource_lifecycle_ui_accept.cjs` 使用全部拦截的本地模拟 API，增加云平台样式、详情 Tab 刷新恢复、严格回退/历史发布、读取失败与窄屏弹窗边界检查。当前截图输出到 `output/playwright/console-cloud-20261204/`，不是现场部署证据。

2026-12-04 用户调整：后续控制台仅聚焦桌面宽屏，`resource_lifecycle_ui_accept.cjs` 不再执行窄屏专项步骤；旧窄屏记录保留为历史证据。

v59 工单恢复：`test_release_tickets_pg.py` 增加原子切换、提交后响应丢失、完成写入失败整笔回滚、旧协议 UNKNOWN、迟到执行 fencing 和真实 owner 锁竞争。2026-12-04 独立 `agentone_v59_release_test` 运行本组及修订/Batch A 产品共 36 项全部通过；未对业务库运行测试。

## v59 完整发布验收（2026-12-04）

- `test_v59_governance_pg.py` 验证候选独立身份/模型/文件作用域、并发修订、生产模型不被测试连接替换、依赖/配额阻断、Mem0 嵌套模型依赖与 owner 证据隔离。
- `v59_accept.py` 必须显式提供环境和节点/Pod 私有夹具路径，真实创建合成用户与资源、调用模型、发布/回退并核对版本；`--verify-routing` 补验实际回复与受控 BYO 失败，`--cleanup` 只关闭/逻辑删除夹具中的资源、清除模型密钥及失效合成令牌。不得作为普通单测自动运行。
- `v59_browser_accept.cjs preview|production` 使用节点私有合成用户夹具，验证真实候选、差异确认、发布记录及成功/失败执行证据；仅桌面宽屏。清理前运行，令牌只进内存，不输出。
- 完整 PostgreSQL 清单逐文件独立数据库验证为 18 组/266 passed，无跳过；同一 DSN 串跑时旧 fixture 存在跨组清理冲突，不能把该方式报为通过。最终 Mem0 修正另在独立库运行 45 项定向检查，并直接用已部署预览镜像内 /app 源码复跑通过。
- 当前本地分组 252 passed / 147 skipped，跳过不计为数据库通过。完整边界见 [正式发布记录](../docs/cluster/v59-正式发布-20261204.md)。

## v60 生命周期、内置模板与 MCP 投影（2026-12-05）

- `test_component_lifecycle_pg.py`：模型/Memory/工具/MCP/技能/知识的影响清单、历史引用与数据引用保护、正常下线排空、撤销与删除守卫、owner 隔离与审计。
- `test_sandbox_templates_pg.py`：内置 Code/Browser 模板、不可变版本、Tool Version/Session 固定引用、容量 revision 仅存储不执行、下线排空、租户 RLS、自定义工具不因缺省模板获得执行权限。
- `test_mcp_projection_pg.py`：目录刷新与只读投影、每工具不可变版本、绑定固定与 drift 拒绝（关闭开关仍校验）、旧未固定绑定兼容、remote 统计、无 sandbox 引用。
- 以上三组随 local/postgres 分组运行；本轮在独立 `agentone_tool_test` 运行 15 项通过。完整 21 文件 PostgreSQL 分组为 282 passed（交接记录）；本地分组 264 passed / 150 skipped，跳过不计数据库通过。
- `v60_accept.py`：显式在预览 API Pod 内复用 `v59_accept.py` 的私有 fixture，验证内置模板、容量未生效、非管理员拒绝、两个 Turn 的 Code Runtime 复用与 invocation 幂等、Tool Session 模板固定、组件保护、关闭 Session 后 Tool Pod 消失。真实创建合成资源，必须显式运行并按 fixture 清理。
- `console_resource_contracts.test.cjs`：控制台资源表单契约；验证 MCP 固定绑定保留、显式刷新、选择变化、旧绑定和输入不被修改。
- `output/v60-20261205/` 保存本轮公开证据（无 token）；截图仅本地合成数据，不是新预览登录浏览器验收。

## v60.5a 服务模式与会话存储（2026-12-05）

- `test_session_store_pg.py`：服务创建时固定 `service_mode=service`，每个服务生成 1:1 逻辑专属 `session_store`；会话写入 `session_store_id`；同一用户两个服务不共享存储；`list_sessions(session_store_id=...)` 只返回本存储会话；`session`/`worker` 模式与 Project 在 v60.5a 明确拒绝。
- 相关回归：`test_batch_a_product`、`test_batch_b_app_isolation`、`test_batch_service_revisions`、`test_release_tickets_pg` 在同一独立 `agentone_tool_test` 通过。
- 本地分组 264 passed / 152 skipped；跳过不计数据库通过。

## v60.5b 沙箱服务与 MCP 分层（2026-12-05）

- `test_sandbox_services_pg.py`：用户自建沙箱服务；code/browser 模板可执行标记、aio 仅定义、自定义镜像必须填镜像、模板版本引用、不可变版本追加、名称唯一、下线后才能删除。
- 预览候选 08 API 实测：创建 code 服务、重复名称 400、追加版本、下线、删除通过。
- 本地分组 264 passed / 155 skipped；跳过不计数据库通过。

## v60.5b 第二增量：Agent 绑定沙箱服务（2026-12-05）

- `test_sandbox_services_pg.py` 增加断言：code 服务版本生成 `tool_version_id`；`normalize` 接受该 Tool Version、不追加内置 `builtin-code-v1`，并置 `tools.code=true`。
- 预览候选 11：`/api/sandbox-services/bindable` 返回 `code-demo` 与 `tv-c34966b4…`；Agent 能力绑定 UI 新增“沙箱服务版本”多选。
- 09/10 启动挂起由 backfill 另开连接等待未提交 DDL 导致；11 改为使用 schema-init 同一连接。

## v60.5b 第三增量：显式发布与槽位绑定（2026-12-05）

- 沙箱服务 v1 默认 DRAFT；`publish` 后才生成可绑定 Tool Version 并进入 `/api/sandbox-services/bindable`。
- Agent 能力绑定改为“槽位”模型：默认一个槽位，可添加最多 4 个；同一沙箱工具（code_run/browser_open 等）不能在多个槽位重复选择。
- `normalize` 新增同类工具重复校验，后端拒绝重复绑定。
- `test_sandbox_services_pg.py` 覆盖发布前后 bindable、重复工具拒绝、并发/名称/生命周期。
- 预览候选 16：发布前后 bindable 实测通过；本地 264 passed / 155 skipped。

## v60.5b 第四增量：内置 MCP 注册迁移（2026-12-05）

- `test_mcp_builtin_pg.py`：平台内置 MCP 作为 `scope=builtin` 的注册服务出现；可被 `mcp_external` 绑定；内置服务禁止用户下线；调用走内部 `mcp_server` 而非外部 HTTP。
- 预览候选 17：`/api/mcp/servers` 与 `/api/mcp/catalog` 均返回“平台内置 MCP”，工具 `runtime_info`、`workspace_rules`。
- 本地分组 264 passed / 157 skipped；跳过不计数据库通过。

## v60.5b 第五增量：MCP 槽位与 Agent 表单收敛（2026-12-05）

- Agent 外部 MCP 改为槽位：默认一个槽位，最多 3 个；选择 MCP 服务后带出工具勾选；同一服务不能重复槽位。
- MCP 服务名可进入详情页查看工具目录；工具数单元格也可直接打开。
- Agent 编辑页能力下拉宽度统一为最大 420px，单行下拉 36px，不再被旧的 `min-height:108px` 拉高。
- 预览候选 19：`sha256:6bee03f9…`；本地契约测试通过。

## v60.5b 第六增量：AIO 组合工具（2026-12-05）

- `aio` 模板发布后生成两个 Tool Version（code_run + browser_open），并记录 `tool_version_ids` 数组。
- Agent 槽位选择一个 AIO 版本会展开为两个 Tool Version；同一工具仍不能重复绑定。
- 旧单工具版本回填 `tool_version_ids=[tool_version_id]`，保持可绑定。
- 预览候选 25：`sha256:b0ebeccf…`；`aio-demo2` 的 bindable 返回 2 个 tool version。

## v60.5b 第七增量：自定义镜像 Code 协议（2026-12-06）

- 自定义沙箱镜像默认暴露 `code_run`；发布后可被 Agent 槽位选择。
- 契约：监听 8099，提供 `/health`、`/execute`、`/files`，使用 `AGENTONE_TOOL_TOKEN` 鉴权；首批只承诺 Code Tool 兼容。
- 预览候选 26：`custom-demo2` 发布后 bindable 返回 1 个 Tool Version；`code_run` 工具。
- 本地/ PG 回归保持；候选 26 待 UI 验证。
