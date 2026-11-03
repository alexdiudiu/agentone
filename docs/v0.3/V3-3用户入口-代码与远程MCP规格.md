# V3-3 用户入口：独立代码与受控远程 MCP

2026-10-28。阶段版preview.1已冻结源码，以下增量单独开发并验证后再部署，不改变已冻结阶段包。

普通作者可在既有Harness接入页选择代码execute与remote MCP各工具，分别匹配已验证的代码模板和host固定连接；不新增Provider厂商或任意端点输入。代码模板发现必须要求register/capability:code、implemented目录、可用实现、匹配profile、READY模板和健康ACTIVE Provider。远程发现要求register/capability:mcp_remote，且固定实现/连接存在，只返回连接ID及工具名，不返回端点、token或CA原文。

UI使用当前catalog与发现结果，只能选择可用项；未开放/无授权项禁用并说明。变动后重新做binding预检，含代码主子环境预算与远程绑定摘要；保存/刷新回读/发布再次服务端验证，旧版本保持不可变。保留Browser精确域名配置，完整选择须遵守8模型工具上限，不能靠前端隐藏或扩大上限绕过。

真实UI验证使用明确候选实现/探针，不伪装线上已启用代码或远程连接。桌面及390px窄屏完成选择、非法/过期选择拒绝、预检、保存与回读；BFF覆盖权限和CSRF、发布固定及撤权。完成后进入Browser+代码+远程MCP+Memory+Workspace真实模型组合Gate，随后Memory与生命周期原计划不变。
