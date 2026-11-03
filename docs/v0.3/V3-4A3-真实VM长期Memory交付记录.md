# V3-4A3 真实 VM 长期 Memory 交付

日期：2026-10-28。对应[真实VM验收规格](V3-4A3-真实VM长期Memory验收规格.md)。**六次实际VM任务全部达到预期，V3-4A的BYO跨会话运行链已验证；生产启用、标准Loop、用户UI与完整遗忘治理仍未完成。**

## 实际运行结果

候选在真实Linux Worker和临时VM broker上启动6次VM，guest使用正式SDK与Mailbox，宿主使用发布固定的Agent/namespace与逐次鉴权。输入只有公开固定值，模型配置未挂载、模型调用0。

| 场景 | 实际结果 | 验证内容 |
|---|---|---|
| 会话A写入 | SUCCEEDED | 先读取不存在的长期fact，再写入total=42/固定label及独立会话KV；Workspace提交公开proof，来源为真实宿主execution/conversation ID |
| 会话B读取 | SUCCEEDED | guest读到同Agent长期fact/revision1，但读不到会话A的session_fact；实际读取结果写入Workspace并由宿主比对 |
| 写入后guest失败 | FAILED（预期） | failure_fact已由宿主事务确认提交，guest退出7；长期记录及来源保留，guest待提交文件未进入Workspace，没有成功结果 |
| 写入后取消 | CANCELED（预期） | cancel_fact的宿主写入已成功提交后取消；长期记录保留，must_not_write没有发生，没有Workspace/成功结果提交。此处确认指宿主提交，不保证guest已收到响应 |
| 读取后注入撤权 | FAILED（预期） | 真实VM发起读取并生成无内容收据，宿主撤销memory:read；精确旧请求重放Denied，原响应不再交给guest，没有成功提交。撤权由候选宿主注入，不冒充控制台操作 |
| 返回会话B复读 | SUCCEEDED | 实际读回正常/失败/取消来源的三条revision1记录；Workspace proof一致 |

随后关闭并清理会话A，清理DONE，长期fact仍存在且来源标记保留。会话级namespace确实不同，未将原KV提升为共享记忆。9条长期调用收据及领域收据没有value明文；guest主动复制到Workspace的公开proof不冒充全域遗忘。

每次执行后主/子租约和实例为0，新进程recovery再次确认0。未更换线上镜像或运行文件，生产目录仍planned，未为线上账号授予长期Memory权限。

## 迁移与证据

- [真实VM报告及候选源码哈希](../../evidence/v03/v34a3-long-memory-rehearsal.json)：6个场景、0模型调用、回收和迁移结果。
- [源码核验](../../evidence/v03/v34a3-source-audit.json)：83个上传文件与本地当前文件一致，真实运行后未改变。
- 业务库独立副本schema16→17、重复初始化通过；48张旧表逻辑行保持一致，842个artifact文件哈希一致；没有自动平台授权或Provider登记。正式业务库仍schema16，副本迁移成功不等于业务库已经升级。
- [44项针对性回归](../../evidence/v03/v34a3-targeted.json)：长期Memory、执行绑定、生命周期和会话执行全部通过。本增量未改产品运行代码，核对A2的12个绑定源码文件未变，沿用[437项完整回归](../../evidence/v03/v34a2-tests.json)，不声称又跑了一次全量。
- [结束线上检查](../../evidence/v03/v34a3-postcheck.json)：17个业务服务正常，Worker恢复/未暂停，原preview.1镜像与部署快照一致，活动执行/父子租约/实例/隔离网络全部0。

Python编译、模式互斥拒绝和git diff --check通过；本轮真实演练首次运行即通过，无需额外VM重跑。

## 阶段决策

V3-4A从基础KV/控制面API、本地发布执行绑定推进至真实BYO VM跨会话运行，已具备进入V3-4B的证据。不能据此宣布V3-4总体完成。

下一步做来源/版本冲突/遗忘治理与用户界面：检查主记录、读取副本、会话/Workspace/导出及备份的范围，定义备份恢复遗忘门禁，明确失败轮写入与删除后的影响。标准Loop接入和生产启用在该门槛后验收，已有Harness运行指纹兼容要求仍须解决。V3-5 Agent/会话生命周期整体验收及V3-6发布保持必做。
