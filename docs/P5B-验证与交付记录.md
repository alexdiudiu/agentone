# P5B CSV报告Agent 验证与交付记录

实施：2026-10-22；收尾：2026-10-23（北京时间）。状态：实现、部署、真实API/网页验收与交付归档完成。

用户没有既有Agent，明确选择新建纯Python CSV报告Agent推进P5B。本阶段验收对象因此是用户选定的业务型参考Agent；没有把它写成外部客户生产代码验收。Agent以独立不可变源码注册，循环/统计工具/报告/历史均在guest内，平台继续提供Runtime、Workspace、Memory与模型连接。

## 交付行为

网页选择CSV报告助手，上传data.csv，输入问题或默认{}。模型自行发出summarize_csv调用，guest内用Decimal算出精确统计，模型再给出中文解读，成功后提交原CSV、report.md、stats.json与history.json。下一次读取上次成功记录，比较数据SHA/行数，延续成功次数。Workspace历史为权威，Memory只保存最后摘要，保留原立即写入语义。

上传是新增workspace_write独立授权，默认不由登录或invoke隐含授予。owner、发布、busy、expected revision及幂等键均在后端校验；上传不触发执行。下载仅当前owner发布的四种固定文件名，text/plain attachment、no-store/nosniff，页面纯文本展示报告。模型只收到有界聚合统计和历史摘要，没有原始CSV；不引入新框架、包、网络权限或MCP服务。

模型代理只新增固定summarize_csv空参数schema，旧runtime_info契约保留。工具由Agent自身执行，不伪装成MCP或宿主工具。Agent最多3轮模型；原有4次模型/16次能力、4KiB请求和512输出token平台限制不放宽。

## 验证

| 层级 | 证据与结果 |
|---|---|
| 核心 | 77项通过（原71+6）；Decimal精确性、CSV格式/行列/数值限制、模型驱动工具与历史、拒绝无工具/失败假成功、固定工具schema、上传并发幂等/授权/owner/busy/版本/文件保留。服务器固定Python3.12镜像执行。 |
| Provider HTTP | 原1组契约通过，旧注册/发布/调用行为继续兼容。新上传真实owner/权限验证另见端到端。 |
| BFF | 5组通过；3组旧作者边界+CSV上传及下载2组。最终Console镜像重复这组检查通过，确认身份映射、幂等键、大小/NUL/未知文件字段、固定文件名与纯文本附件。 |
| 真实运行1 | VM，3行amount=400，runs1，Workspace revision2，模型2次，本地统计工具1次。 |
| 真实运行2 | 同源MicroVM，共同Workspace/Memory/Session，新增一行后amount=450，runs2，Workspace revision4，读取Memory runs1。模型2次、工具1次。 |
| 非法CSV | 不规则行执行FAILED，未提交Workspace，历史仍runs2；不伪造报告。 |
| 取消 | 实际进入RUNNING后取消，CANCELED且资源释放，未提交Workspace。 |
| 恢复运行 | 修正CSV后VM成功，amount=450，runs3，Workspace revision7，读取Memory runs2。模型2次、工具1次。 |
| 网页第1轮 | 上传3行CSV→显式调用→成功runs4/amount400/Workspace9；读取上次runs3、行数变化-1；实际下载report.md，文件SHA与不可变结果匹配。 |
| 网页第2轮 | 上传新增一行CSV→显式调用→成功runs5/amount450/Workspace11；读取上次runs4、行数变化+1。第二份实际下载报告SHA匹配，详见browser-run5.log。 |

前三次API执行的ID、report SHA、统计、Runtime和工具次数见 `evidence/p5b/acceptance.json`；网页证据与报告保存在evidence/p5b及output/playwright/p5b-*。

跨Runtime使用同一Version、Workspace、Memory、Session，MicroVM来自内部运维验收Revision。网页发布始终固定VM，未新增对话语义选Runtime。执行页标注实际Runtime，避免将MicroVM验收运行误认成VM。

## 部署与恢复

Provider0.11.0/schema6，镜像 `agentone-provider-lab:c784517937ae158b`，ID `sha256:2c2fdf0c7defd769f47b5ed509dba590d5b607d10ffda56cca7a642fbe34f7fa`。

最终Console `agentone-console-lab:p5b-1ea2a16fa3246cd1`，ID `sha256:ed6a8614f2f0694966f00785f3f780a6ba6b5a4d0c61b23459a1cd1fb70d0a06`。仅后者修正通用默认输入{}和下载链接轮询稳定性；Provider验收逻辑未再改变。

私有备份 `/opt/agent-one-lab/backups/provider-pre-p5b.sqlite3`，0600，quick_check通过。users配置、Provider env及旧Console compose位于backups/p5b-*.before，仅服务器保留。schema6不变；不清理旧资产来绕过额度。新增1个产品、1个发布、1个正式Revision和1个MicroVM技术验收Revision。

原4个参考/作者Workspace与实施前revision及内容SHA对比不变；模型凭据仅Worker挂载，Container审核目录RO，原体验码保留。最终共5次分析成功（3次API、2次网页），实际模型10次均OK；另有1次失败、1次运行中取消。当前4行amount450/quantity7，成功记录5、Workspace11，0活动租约/0非终态执行。桌面1440×1000与手机390×844视觉检查通过。最终账本/挂载/健康详见final-audit.json。源码归档与镜像校验清单见deploy/p5b/RELEASE.json，私有数据库、凭据和浏览器会话不进入源码包。

回退先确保无活动执行/租约，再恢复P5A2的镜像/env/compose，移除workspace_write授权并重启。保留所有当前业务数据和审计表，不把旧DB覆盖回来。历史验证脚本按当时基线断言，后续用户修改数据时不得为通过脚本重置Workspace。

## 后续决策

P5B在用户选定的CSV业务参考Agent范围内收口。下一阶段P6做集成回归、备份恢复演练与演示交接。外部客户生产项目、生产身份/租户、公共Endpoint、任意依赖镜像及通用MCP/记忆平台仍需独立验证，不以本次结果扩大结论。
