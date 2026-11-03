# V3-4A 长期 Memory 基础规格

日期：2026-10-28。V3-3运行候选验收之后的首个Memory增量。

## 产品与现状

会话历史、框架checkpoint、Workspace和显式Memory分别存储。现有memory_documents为会话/旧服务绑定KV，没有revision、来源及单key删除标记；put直接覆盖，调用审计累计4096条会使namespace永久拒绝新调用。这些行为不适合直接作为长期Memory，不将已有会话namespace自动提升为共享范围。

本增量交付可信控制面的长期Memory存储与管理API，不接guest工具、不改Harness目录planned状态、不自动授予权限、不部署。namespace唯一作用域为(owner,agent_products.id)，Agent版本/发布更新不更换作用域；不同owner或Agent不共享。Agent发布前也可显式创建，未准备出稳定product_id的draft不能创建长期namespace。

权限memory:read与memory:write独立；平台管理权限不包含内容读取。创建namespace另需register；写入者只能使用自身Agent，管理员没有越权。HTTP请求不接受owner、namespace、writer或来源会话/执行等身份字段。控制面编辑的来源明确是owner，执行来源留空；guest来源与绑定待下一增量从宿主执行上下文生成。

## 数据与契约

增量schema17新增long_memory_namespaces、long_memory_records、long_memory_receipts、long_memory_audit。已有表及数据不改。Store.init可重复，schema16旧库无自动创建长期namespace、授权或迁移旧KV。生产仍schema16，发布迁移另验。

record至少包含key、当前value、revision、ACTIVE/DELETED、writer_kind/writer_id、source_conversation_id/source_execution_id、created_at/updated_at。key为1..64 ASCII标识，value是有限JSON且UTF8不超过1024字节。每namespace最多32条ACTIVE、32768字节；总key（含删除标记）最多256，属于存储容量限制。审计与幂等收据不以累计调用条数封死namespace；本增量不承诺审计长期归档/清理已完成。

get不存在返回revision0/MISSING；删除标记返回当前revision/DELETED，不返回旧value。put和delete要求expected_revision（非负int，拒绝bool）；当前版本不一致返回409，禁止静默覆盖。不存在的key可用expected_revision0创建；删除不存在key也写入revision1删除标记。主动重建已删除key必须提供当前删除版本，旧expected_revision无法复活数据。

每次mutation带1..128字符幂等键。作用域namespace内跨操作唯一；同键不同请求冲突。写入+版本+收据+审计同一BEGIN IMMEDIATE事务完成。重放先查当前所有权与所需权限，再返回原收据；收据仅含操作/key/applied_revision，不含value或“当前状态”。删除后重放旧写入仅返回旧收据，不重新执行、不恢复内容。get始终读当前记录，无缓存私有值。

单key删除清除当前value，保留无内容删除标记；收据与审计从不存value，无历史明文副本。不宣称已清除SQLite空闲页/WAL、备份、历史对话、模型上下文及导出；这些副本治理和恢复后遗忘重放属于V3-4B，guest启用前必须完成边界检查。Agent下线可管理记忆；Agent删除不级联删长期Memory，已删除Agent禁止创建namespace或put，所有者仍可检查和delete已保留记录。

## 管理接口

- POST /agentone/v3/agents/{agent_id}/long-memory：显式创建/取得唯一namespace，空JSON体，Idempotency-Key；只创建namespace，不分配沙箱或模型。
- GET /agentone/v3/agents/{agent_id}/long-memory：namespace元数据与容量。
- GET /agentone/v3/agents/{agent_id}/long-memory/records：按key游标分页，默认不列删除标记。
- GET /agentone/v3/agents/{agent_id}/long-memory/records/{key}：当前值/版本/来源。
- PUT /agentone/v3/agents/{agent_id}/long-memory/records/{key}：{expected_revision,value}及Idempotency-Key。
- POST /agentone/v3/agents/{agent_id}/long-memory/records/{key}/delete：{expected_revision}及Idempotency-Key。

严格body字段、权限403、其他owner资源404、冲突409、容量429、输入422。返回写入收据不暴露value，写权限不能隐含读权限。删除需要write，读只读权限不能删除。

## 验收与后续

验证两Agent/两owner隔离、显式权限与撤权后重放、CAS并发仅一个成功、删除/旧写重放/主动重建、相同幂等键跨操作冲突、容量边界、无明文收据/审计、重复schema16→17迁移保留旧数据、已删除Agent边界、HTTP字段注入与权限。无需真实模型或新云服务。

完成此增量不等于跨会话guest运行完成。下一步V3-4A2把scope/读写操作固定到发布和会话绑定，接入共享序号、逐次授权与SDK；随后V3-4B来源UI、失败轮写入、遗忘副本及真实跨会话验收。
