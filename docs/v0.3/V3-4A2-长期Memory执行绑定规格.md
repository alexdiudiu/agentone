# V3-4A2 长期 Memory 发布与执行绑定

日期：2026-10-28。承接A1的schema17存储/API。此增量实现BYO候选工具链，本地验证；真实VM跨会话运行、标准Loop工具及用户UI仍为后续验收，生产目录保持planned。

## 产品边界

作者显式创建(owner,Agent)长期namespace，再在BYO Harness声明memory_longterm及get/put/delete操作。发布由宿主产品ID推导namespace，不接受用户指定namespace或actor。未选择长期记忆的旧发布和会话不获得能力；会话级Memory继续独立。不同发布与新会话可引用同一Agent长期namespace，其他owner/Agent不共享。

所选get要求memory:read，put/delete要求memory:write。声明操作和实现摘要固定在publication_harness，创建会话时生成可撤销external_bindings，执行请求固定绑定摘要。binding preview对长期记忆声明要求已准备且归当前作者的agent_id，并解析同一namespace；旧预检请求不受影响。执行每次调用均检查父租约RUNNING/READY/未取消/未过期、invoke、完整Harness、当前权限及会话绑定，撤销后禁止新请求和缓存重放。关闭会话禁止新轮；已取消轮禁止调用；已关闭/删除会话及Agent不授权新执行。

标准Loop暂不支持memory_longterm声明；guest目录默认planned，只有测试候选显式激活BYO。避免在副本遗忘治理前把长期内容发送给模型并误称已经完成遗忘。

## 调用协议

SDK call('long_memory.get',key)、call('long_memory.put',key,value,expected_revision=n)、call('long_memory.delete',key,expected_revision=n)。请求字段仅seq/op/key及对应value/expected_revision，禁止namespace/owner/source等身份字段。共用24个连续序号；PENDING以及旧网关DOWNSTREAM_TIMEOUT/DOWNSTREAM_FAILED/INTERRUPTED均阻止后续长期Memory调用，不另设第二套guest序号。

使用external_calls kind=memory_longterm保存本次请求摘要、状态和无value收据，不新建schema版本。put/delete与领域版本变更、来源、领域收据、外部调用收据同事务提交；CAS冲突和数据配额返回明确错误收据，可继续下一seq；不伪装成成功或未知外部副作用。领域幂等键由宿主执行ID/seq生成，guest不能选择。

get首次返回当前记录，收据仅存key/revision/state，不存value。精确请求重放必须重新授权；记录未改变时从当前存储重建返回，版本或状态改变返回MEMORY_CHANGED且不返回旧value，防止删除后从调用缓存取回内容。put/delete重放只返回原操作收据且不重新执行。其行为区别于一般不可变外部结果缓存，SDK与测试需显式覆盖。

执行写入的writer_kind=execution、writer_id=真实execution ID，来源会话/执行由宿主绑定推导，记录保留失败/取消轮已经确认的写入；取消不是已确认Memory写入的回滚。审计和宿主收据不存明文value；guest工作目录仍存在工具响应，随资源回收清理；复制到消息/Workspace的内容不在本增量声称可全域遗忘。

## 验收与下一步

本地验证固定发布、同Agent跨会话持久读取、会话KV独立、跨Agent/owner拒绝、来源真实性、get/写入撤权后重放、删除后旧读无私有缓存、旧写不复活、CAS并发/冲突收据、共享序号/未知阻塞、取消/过期、SDK邮箱及关闭/删除会话保持长期数据。完整回归通过后记录“本地接线通过”，不冒充真实VM跨会话验收已完成。

下一步真实隔离VM SDK跨会话运行与失败轮写入验收；V3-4B完成来源/冲突/遗忘UI、备份恢复与副本门禁，然后再开放标准Loop和生产配置。
