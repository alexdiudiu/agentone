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

## 资源生命周期补齐

- `test_cluster_resource_lifecycle.py`：本地 API 认证/owner/旧 DELETE 入口守卫与事务失败边界；独立 PostgreSQL 部分覆盖下线/恢复、应用撤销、引用保护、固定能力保留、资源释放守卫与会话关闭。两部分分别随 local/postgres 分组运行。DSN 未配置的跳过不算数据库验证。
- PostgreSQL 组同时包含本次涉及的 `test_batch_c_capabilities.py`。知识删除改为先下线并检查引用。
- `resource_lifecycle_ui_accept.cjs`：本地真实浏览器、完全拦截的模拟 API；验证弹窗取消不写入、各类资源操作、引用拒绝提示、应用停用控件、关闭会话及窄屏。使用现有 Playwright 模块，可通过 `PLAYWRIGHT_MODULE`、`PLAYWRIGHT_CHROMIUM_EXECUTABLE` 指定本机安装。运行 `node tests/resource_lifecycle_ui_accept.cjs`，输出在 `output/playwright/resource-lifecycle-20261123/`，不连接集群。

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
