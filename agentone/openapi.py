"""Hand-maintained OpenAPI 3 description of the public control-plane API."""


def _op(summary, method="get", tag="core", body=True, scope=None):
    operation = {"summary": summary, "tags": [tag],
                 "security": [{"BearerAuth": []}]}
    if body and method in ("post", "put", "patch"):
        operation["requestBody"] = {
            "content": {"application/json": {"schema": {"type": "object"}}}}
    if scope:
        operation["description"] = scope
    return operation


def spec():
    paths = {}

    def add(path, method, summary, tag="core", scope=None, body=True):
        paths.setdefault(path, {})[method] = _op(
            summary, method, tag, body, scope)

    add("/api/agents", "get", "列出智能体", "agents", body=False)
    add("/api/agents", "post", "创建智能体", "agents")
    add("/api/agents/{id}/draft", "get", "读取草稿", "agents", body=False)
    add("/api/agents/{id}/draft", "post", "保存草稿（模式/指令/能力绑定）", "agents")
    add("/api/agents/{id}/versions", "post", "创建不可变版本", "agents")
    add("/api/agents/{id}/publications", "post", "发布版本", "agents")
    add("/api/agents/{id}/deployments", "post", "创建智能体服务", "services")
    add("/api/deployments/{id}/sessions", "post", "创建会话", "sessions")
    add("/api/sessions/{id}/turns", "post", "提交一轮", "sessions")
    add("/api/turns/{id}", "get", "查询轮次状态/回复", "sessions", body=False)
    add("/api/turns/{id}/cancel", "post", "取消轮次", "sessions")
    add("/api/turns/{id}/resume", "post", "从安全点续跑", "sessions")
    add("/api/approvals", "get", "列出工具审批", "approvals", body=False)
    add("/api/approvals/{id}/decide", "post", "批准或拒绝", "approvals")
    add("/api/knowledge/bases", "get", "列出知识库", "knowledge", body=False)
    add("/api/knowledge/bases", "post", "创建知识库", "knowledge")
    add("/api/knowledge/bases/{id}/documents", "post",
        "上传文档（base64，PDF/DOCX/MD/HTML/TXT）", "knowledge")
    add("/api/knowledge/{id}/chunks", "get", "分块预览", "knowledge", body=False)
    add("/api/knowledge/search", "post", "检索调试", "knowledge")
    add("/api/skills/package", "post", "创建技能包", "skills")
    add("/api/skills/{id}/versions/package", "post", "发布技能新版本", "skills")
    add("/api/skills/{id}/versions/{vid}/export", "get", "导出技能 ZIP",
        "skills", body=False)
    add("/api/images/repositories", "get", "列出镜像仓库", "images", body=False)
    add("/api/images/repositories", "post", "创建镜像仓库", "images")
    add("/api/images/deployable", "get", "可部署镜像版本", "images", body=False)
    add("/api/mcp/servers", "get", "列出外部 MCP 服务", "mcp", body=False)
    add("/api/mcp/servers", "post", "注册外部 MCP 服务", "mcp")
    add("/api/mcp/servers/{id}/refresh", "post", "刷新工具目录", "mcp")
    add("/api/quotas", "get", "读取配额", "governance", body=False)
    add("/api/quotas", "post", "修改配额", "governance")
    add("/api/notifications", "get", "列出通知渠道", "governance", body=False)
    add("/api/notifications", "post", "创建通知渠道", "governance")
    add("/api/ops/overview", "get", "运行观测", "governance", body=False)
    add("/api/usage", "get", "用量统计", "governance", body=False)
    add("/api/agent-templates", "get", "内置智能体模板", "templates",
        body=False)
    add("/api/agents/from-template", "post", "从模板创建智能体", "templates")

    for path,method,summary in [
        ('/api/deployments/{id}/candidate','get','读取候选线'),
        ('/api/deployments/{id}/candidate','post','更新候选（需 expected_revision 和独立测试模型连接）'),
        ('/api/deployments/{id}/candidate/debug','post','创建隔离候选调试会话'),
        ('/api/deployments/{id}/candidate/promote','post','发布候选（需 expected_revision/expected_generation）'),
        ('/api/deployments/{id}/validate','post','发布前依赖授权额度校验与差异'),
        ('/api/deployments/{id}/releases','get','发布工单列表'),
        ('/api/deployments/{id}/releases','post','发布新修订'),
        ('/api/deployments/{id}/rollback','post','完整回退上一修订'),
        ('/api/releases/{id}/cancel','post','取消未切换的新协议发布'),
        ('/api/turns/{id}/evidence','get','执行关联证据与失败归因')]:
        add(path,method,summary,'governance',body=method!='get')
    for path,method,summary in [
        ('/api/tools','get','工具目录；source=native|mcp'),
        ('/api/tools/{id}/versions','get','不可变工具版本及模板/远程来源'),
        ('/api/components/{kind}/{id}/impact','get','组件使用方与删除阻断；owner/tenant 范围'),
        ('/api/components/{kind}/{id}/lifecycle','post','组件下线排空、恢复与受保护逻辑删除'),
        ('/api/sandbox-templates','get','内置沙箱模板与版本；capacity_applied=false'),
        ('/api/sandbox-templates/{id}/impact','get','管理员：模板使用方'),
        ('/api/sandbox-templates/{id}/capacity','post','管理员：仅保存容量配置，不执行扩缩'),
        ('/api/sandbox-templates/{id}/versions','post','管理员：创建不可变内置模板版本'),
        ('/api/sandbox-templates/{id}/lifecycle','post','管理员：模板下线排空/恢复/引用保护')]:
        add(path,method,summary,'components',body=method!='get')
    paths['/api/components/{kind}/{id}/lifecycle']['post']['requestBody']['content']['application/json']['schema'] = {
        'type':'object','required':['action','expected_state'],'properties':{
            'action':{'type':'string','enum':['offline','restore','delete']},
            'expected_state':{'type':'string','enum':['ACTIVE','OFFLINE','DISABLED']}}}
    paths['/api/sandbox-templates/{id}/capacity']['post']['requestBody']['content']['application/json']['schema'] = {
        'type':'object','required':['expected_revision','capacity_policy'],'properties':{
            'expected_revision':{'type':'integer','minimum':1},
            'capacity_policy':{'type':'object','required':['min_idle','max_instances','prewarm_enabled'],
                'properties':{'min_idle':{'type':'integer','minimum':0,'maximum':1000},
                              'max_instances':{'type':'integer','minimum':0,'maximum':1000},
                              'prewarm_enabled':{'type':'boolean'}}}}}
    return {
        "openapi": "3.0.3",
        "info": {"title": "AgentOne API", "version": "v60",
                 "description": "控制面 API；所有请求使用 Bearer 用户令牌。"},
        "servers": [{"url": "/"}],
        "components": {
            "securitySchemes": {"BearerAuth": {"type": "http",
                                              "scheme": "bearer"}}},
        "paths": paths,
    }
