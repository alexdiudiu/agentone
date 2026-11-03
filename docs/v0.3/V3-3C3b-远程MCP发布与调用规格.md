# V3-3C3b 远程 MCP 发布与调用接线

2026-10-28。依赖C3a固定TLS传输。生产目录保持planned、host连接注册为空；本单元在候选显式注入连接，后续用户入口/部署Gate再启用。

Harness声明mcp_remote/runtime_info或workspace_rules，发布需要capability:mcp_remote。host唯一固定连接runtime-docs-http-v1，冻结公开连接/CA/目录摘要与实现摘要，拒绝连接或实现漂移；凭据轮换不改变固定连接描述。URL/token/CA原文不持久化到发布/执行/guest。

会话复制不可变remote绑定到external_bindings（复用现有表，无schema升级），支持单会话撤销。SDK使用mcp_remote.list/call，由host从执行与发布中确定连接，guest只能传seq/tool/arguments。与本地MCP共享8次配额，与Memory/模型/受管环境共用24次连续序号。远程只开放预置只读工具，不增加任意地址、动态目录或反向执行能力。

调用前持久写external_calls PENDING，任何提交后的异常/超时/取消保留PENDING未知状态，缓存重放返回RESULT_UNKNOWN、不重发，所有能力拒绝后续新seq。确定权限/工具拒绝不调用服务；成功结果在第二次授权后才持久可见；撤权后即使已有缓存也不返回。事件审计不含参数、结果、端点或凭据。会话清理复用external_calls内容擦除规则。

预检验证固定连接和权限但不联网。标准Loop使用remote_runtime_info/remote_workspace_rules映射，工具上限仍8。

验收包含本地权限/绑定漂移/单会话撤销/缓存/共享seq与配额/未知/取消及SDK与Loop映射。真实Linux候选Worker中，VM BYO通过SDK/mailbox经host TLS客户端访问独立HTTP MCP服务，显式写Memory/Workspace；验证正常、调用后取消与未知不重发，并确认实例/租约清零及原Worker恢复。不调用真实模型；模型组合链仍属后续总Gate。
