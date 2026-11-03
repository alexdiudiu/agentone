# V3-4A2 长期 Memory 执行绑定交付

日期：2026-10-28。对应[执行绑定规格](V3-4A2-长期Memory执行绑定规格.md)。状态：**BYO候选发布/会话/执行/邮箱/SDK本地接线通过，437项完整回归通过；未部署，真实VM跨会话链待验。**

## 已实现

BYO Harness可显式声明memory_longterm的get/put/delete。目录默认仍planned，仅本地候选测试显式激活；标准Loop不接受此声明，未自动引入模型工具。所选get要求memory:read，put/delete要求memory:write；发布前必须已有该owner/Agent的长期namespace。namespace由宿主实际产品ID解析，不接受guest选择身份或namespace。

发布固定Agent/namespace/操作/实现源码摘要；会话创建可撤销external_binding；执行请求固定该绑定与Harness摘要。父租约、invoke、当前完整Harness权限、Agent归属、会话/轮次/执行对应关系和绑定状态逐次检查。撤权、取消、过期或绑定被撤销后，精确旧请求重放也被拒。

binding preview新增可选agent_id：对不含长期记忆的旧请求无影响；长期记忆声明必须提供已准备且归当前作者的Agent，否则422/404。预检与发布使用同一作用域解析逻辑，没有只检声明不检namespace的虚假成功。

SDK增加long_memory.get/put/delete，写入/删除必须传expected_revision。宿主在既有external_calls账本中记录kind=memory_longterm，共享24个序号；schema仍17，没有独立guest序号。PENDING未知调用和旧网关DOWNSTREAM_TIMEOUT/DOWNSTREAM_FAILED/INTERRUPTED均阻止后续长期Memory写入。

长期记录、来源、领域幂等收据和执行调用收据同事务提交。写入来源由宿主生成execution/conversation ID，HTTP和guest均不能伪造。内部执行幂等键使用公开幂等键语法不允许的前缀，防止控制面请求占用guest执行收据。CAS冲突与容量错误形成明确错误收据，可使用下一序号处理；不会静默覆盖。

读取回执只存revision/state，不存value。精确get重放重新授权，再从当前记录重建结果；版本/状态变化返回MEMORY_CHANGED而不泄露旧值。旧put/delete重放只返回原操作收据，不重复执行；删除后旧写入不复活记录。

## 验证

[437项完整回归](../../evidence/v03/v34a2-tests.json)：0失败、0错误、0跳过；本轮17项新增绑定/调用测试。另有前一版436项全量及补充预检后的21项针对性验证，最终437项为最终代码依据。

本地场景覆盖：同Agent新会话读取长期记录且会话KV仍独立；失败轮中已确认写入仍保留；关闭/清理会话不删除长期记忆；其他Agent解析自己的namespace；跨owner发布拒绝；当前权限和绑定撤销前置于重放；删除后旧get不返回内容/旧put不重写；来源为真实宿主执行身份；共享序号与未知阻塞；取消/过期；请求身份字段注入拒绝；SDK字段与Mailbox派发；planned与标准Loop拒绝；预检只解析已准备且归属正确的Agent。

“同Agent跨会话读取”在此指真实领域/SQLite和宿主调用代码，VM实例/guest进程由测试夹具替代，不冒充真实VM运行验收。Mailbox使用测试instance，SDK使用临时邮箱文件。没有调用模型、Docker、VM或服务器，也没有更改线上数据。

本地开发首轮因external_bindings的现有扁平返回结构匹配错误，准入失败；修正为与既有ExternalCapabilities.binding一致后通过。另将“旧MCP超时”与“进程中断遗留PENDING”分开测试，长期Memory对两者均停止推进。没有通过放宽鉴权或忽略错误通过验收。

[源码证据](../../evidence/v03/v34a2-binding.json)。Python编译和git diff --check通过。

## 未完成与发布约束

线上保持preview.1/schema16。长期Memory目录仍planned，没有自动授权或UI入口；schema17尚未在业务库迁移。标准Loop、真实VM跨会话、来源/冲突/遗忘UI、备份恢复遗忘门禁与副本盘点仍待后续验收。BYO可以主动复制工具结果到文件/消息，不能宣称删除主记录已删除所有副本。

SDK和conversation protocol源码已变化，已有Harness固定了运行文件指纹，不能在发布时静默替换旧指纹或宣称所有旧发布会自动兼容。正式部署需保留旧运行实现或按明确版本迁移/重新发布策略验收，此项保留为发布Gate要求；本轮未改旧publication数据。

下一步：V3-4A3在隔离真实VM中做显式跨会话读取、来源/失败写入/撤权与清理验证，不消耗模型调用；随后V3-4B副本治理和用户界面，再进入V3-5/V3-6。Browser/代码/远程MCP生产启用与组件UI部署仍为发布待办。
