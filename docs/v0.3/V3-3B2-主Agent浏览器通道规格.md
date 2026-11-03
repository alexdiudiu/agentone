# V3-3B2 主Agent浏览器能力通道

2026-10-26。B2分为a主Agent实际调用与b受控公共URL出站；先通过a，再开放外部页面。Browser在整阶段通过前仍不进入公开目录。

## B2a 产品契约

真实VM中的BYO主Agent，通过既有串行SDK/邮箱调用browser.acquire、browser.navigate、browser.extract，环境由发布固定模板分配。guest不选择Provider、owner、实例、连接地址或脚本。navigate在a阶段只接受固定validation-catalog目标；extract使用host固定只读DOM表达式。声明navigate不隐含extract，两个操作独立授权；需要当前invoke与capability:browser。

调用结果可进入本轮输出和Workspace，按现有发布读写能力约束持久化。删除会话时清理工具收据里的页面内容。运行失败、撤权、取消均不自动重发未知导航。Browser句柄和工具结果在每次重放前仍鉴权，不能靠缓存绕过撤权。

## 技术与恢复

schema16添加managed_tool_calls，保存seq、操作、请求摘要、资源引用、状态与有界响应，与Memory/MCP/model和环境分配共用连续seq和24次总限额。幂等PENDING提交后才调用浏览器；结果未知或进程中断保留UNKNOWN/PENDING，后续请求不得掩盖未知结果。公开事件不写URL、页面正文或参数。

Worker显式注入受管适配器；邮箱按固定op分发，guest只收到能力描述和统一SDK路径。Browser分配和工具调用分别计入总预算。SDK为首次创建和浏览器操作设独立有界等待，超时停止该轮后续调用。Worker在工具前后检查取消、期限和停止，finally回收主子环境；不得因主环境先释放而漏回收子环境。

可信工具网关从持久执行读取固定Harness，复查父租约、权限、声明操作、实现指纹和本执行的READY资源，绝不接受来自guest的资源id。资源/参数跨种类seq冲突拒绝；旧发布没有Browser时不能进入该路径。

B2a验收：真实VM→SDK→邮箱→网关→真实独立Chromium→动态DOM→VM结果/Workspace，全链路来源可追踪；取消/撤权/超时/未知结果、缓存拒绝和共享序号本地测试；真实运行后无遗留主子资源。候选仅在隔离数据库显式授予权限和启用固定Browser目录，不修改线上授权或目录。无模型请求。

## B2b 尚未开放的出站

需要另外实现发布固定的目标白名单、DNS/IP固定与私网/元数据拒绝、TLS、重定向逐跳检查、子资源/下载/弹窗/WebSocket限制和传输/页面大小上限。浏览器不能通过host网络直连任意目标，URL允许列表也不能只检查首次导航。a阶段无外网、无用户URL，不以固定夹具代替b阶段验收。
