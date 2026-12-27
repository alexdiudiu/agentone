"""Runtime limits registry with platform and tenant overrides.

Business limits are declared once here, shown in the console, and enforced
through ``resolve()``.  Platform defaults live in ``platform_limits``; tenant
overrides live in the RLS-scoped ``tenant_limits`` table.  Environment
variables remain only as first-boot defaults for existing deployments.
"""
from dataclasses import dataclass
import logging

from . import config

log = logging.getLogger("agentone.limits")


@dataclass(frozen=True)
class LimitSpec:
    key: str
    label: str
    default: int
    minimum: int
    maximum: int
    unit: str = ""
    group: str = ""
    description: str = ""


def _bounded(default, minimum, maximum):
    return max(minimum, min(maximum, int(default)))


def _spec(key, label, default, minimum, maximum, unit="", group="", description=""):
    return LimitSpec(key, label, _bounded(default, minimum, maximum), minimum,
                     maximum, unit, group, description)


SCHEMA = """
CREATE TABLE IF NOT EXISTS platform_limits (
  key TEXT PRIMARY KEY,
  value BIGINT NOT NULL,
  updated_by TEXT,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS tenant_limits (
  tenant_id TEXT NOT NULL DEFAULT 'default',
  key TEXT NOT NULL,
  value BIGINT NOT NULL,
  updated_by TEXT,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, key)
);
"""


LIMIT_SPECS = {
    # Input and model
    'input_max_bytes': _spec(
        'input_max_bytes', '单轮输入上限', config.INPUT_MAX_BYTES, 1024, 1048576,
        'bytes', '输入与模型', '控制台、外部应用与 Endpoint 单个 turn 的输入字节数'),
    'model_max_tokens': _spec(
        'model_max_tokens', '单次模型输出 Token', config.MODEL_MAX_TOKENS, 256, 32768,
        'tokens', '输入与模型', '模型请求的 max_tokens 输出上限'),
    'model_request_max_bytes': _spec(
        'model_request_max_bytes', '模型请求体上限', config.MODEL_REQUEST_MAX_BYTES, 160000, 16 * 1024 * 1024,
        'bytes', '输入与模型', '发送给模型提供方的 messages/tools 请求体上限'),
    'model_text_max_chars': _spec(
        'model_text_max_chars', '模型文本块上限', config.MODEL_TEXT_MAX_CHARS, 4000, 1000000,
        'chars', '输入与模型', '模型返回 text 内容块的最大字符数'),
    'model_result_max_bytes': _spec(
        'model_result_max_bytes', '模型结果上限', config.MODEL_RESULT_MAX_BYTES, 80000, 4 * 1024 * 1024,
        'bytes', '输入与模型', '归一化模型响应 JSON 的最大字节数'),
    'model_stream_max_bytes': _spec(
        'model_stream_max_bytes', '模型流式总上限', config.MODEL_STREAM_MAX_BYTES, 256 * 1024, 16 * 1024 * 1024,
        'bytes', '输入与模型', '单个模型 SSE 流累计字节上限'),
    'model_stream_max_line_bytes': _spec(
        'model_stream_max_line_bytes', '模型流单行上限', config.MODEL_STREAM_MAX_LINE_BYTES, 4096, 2 * 1024 * 1024,
        'bytes', '输入与模型', '单个模型 SSE 行字节上限'),

    'model_embed_timeout_seconds': _spec(
        'model_embed_timeout_seconds', 'Embedding 超时', config.MODEL_EMBED_TIMEOUT_SECONDS, 5, 3600,
        'seconds', '输入与模型', 'Embedding 提供方单次请求超时时间'),
    'knowledge_embed_batch_size': _spec(
        'knowledge_embed_batch_size', '知识库向量化批大小', config.KNOWLEDGE_EMBED_BATCH_SIZE, 1, 64,
        'chunks', '输入与模型', '知识库索引进度更新与 Embedding 每次请求的块数'),

    'context_compaction_percent': _spec(
        'context_compaction_percent', '上下文压缩触发阈值', 75, 30, 95,
        '%', '输入与模型', '上下文估算达到可用窗口该比例时压缩历史与旧工具结果'),
    'context_tool_result_max_bytes': _spec(
        'context_tool_result_max_bytes', '单条工具结果回传上限', 32768, 1024, 1024 * 1024,
        'bytes', '输入与模型', '单条工具结果写入模型上下文的字节上限；超出截断并保留标记'),
    'context_history_max_turns': _spec(
        'context_history_max_turns', '历史带入最大轮次', 30, 1, 500,
        'turns', '输入与模型', '新 Turn 从数据库带入的历史成功轮次数量上限'),
    'context_history_max_bytes': _spec(
        'context_history_max_bytes', '历史带入字节上限', 262144, 16384, 4 * 1024 * 1024,
        'bytes', '输入与模型', '新 Turn 从数据库带入历史消息的总字节上限'),

    # Guest standard loop and tool runtimes
    'guest_write_file_max_bytes': _spec(
        'guest_write_file_max_bytes', 'write_file 单次写入', config.GUEST_WRITE_FILE_MAX_BYTES, 8000, 16 * 1024 * 1024,
        'bytes', '工具与工作区', '标准 Loop write_file 工具单次写入内容上限'),
    'guest_read_file_max_chars': _spec(
        'guest_read_file_max_chars', 'read_file 返回上限', config.GUEST_READ_FILE_MAX_CHARS, 4000, 1000000,
        'chars', '工具与工作区', '标准 Loop read_file 单次返回字符数'),
    'code_output_max_bytes': _spec(
        'code_output_max_bytes', '代码工具输出上限', config.CODE_OUTPUT_MAX_BYTES, 8000, 1024 * 1024,
        'bytes', '工具与工作区', 'code_run stdout/stderr 单路截断上限'),
    'code_tool_max_bytes': _spec(
        'code_tool_max_bytes', '代码工具源码上限', config.CODE_TOOL_MAX_BYTES, 4096, 1024 * 1024,
        'bytes', '工具与工作区', '单次 code_run 提交的 Python 源码字节上限'),
    'code_tool_max_files': _spec(
        'code_tool_max_files', '代码工具文件数上限', config.CODE_TOOL_MAX_FILES, 1, 128,
        'files', '工具与工作区', '代码工具输入/输出/会话输入文件数量上限'),
    'code_tool_max_file_bytes': _spec(
        'code_tool_max_file_bytes', '代码工具单文件上限', config.CODE_TOOL_MAX_FILE_BYTES, 1024 * 1024, 64 * 1024 * 1024,
        'bytes', '工具与工作区', '代码工具单个输入/输出文件字节上限'),
    'tool_workspace_max_files': _spec(
        'tool_workspace_max_files', '工具工作区文件数上限', 128, 1, 1000,
        'files', '工具与工作区', 'code_run/browser_open 共享工作区文件数量'),
    'tool_workspace_max_total_bytes': _spec(
        'tool_workspace_max_total_bytes', '工具工作区总字节上限', 64 * 1024 * 1024, 4 * 1024 * 1024, 1024 * 1024 * 1024,
        'bytes', '工具与工作区', 'code_run/browser_open 共享工作区总字节数'),
    'code_tool_timeout_seconds': _spec(
        'code_tool_timeout_seconds', '代码工具超时', config.CODE_TOOL_TIMEOUT_SECONDS, 3, 600,
        'seconds', '工具与工作区', 'code_run 单次执行超时时间'),
    'browser_max_text_bytes': _spec(
        'browser_max_text_bytes', '浏览器文本上限', config.BROWSER_MAX_TEXT_BYTES, 8000, 1024 * 1024,
        'bytes', '工具与工作区', 'browser_open inspect 返回页面文本字节上限'),
    'browser_max_download_bytes': _spec(
        'browser_max_download_bytes', '浏览器下载上限', config.BROWSER_MAX_DOWNLOAD_BYTES, 1024 * 1024, 128 * 1024 * 1024,
        'bytes', '工具与工作区', 'browser_open 单个下载/截图/PDF 文件字节上限'),
    'browser_tool_timeout_seconds': _spec(
        'browser_tool_timeout_seconds', '浏览器工具超时', config.BROWSER_TOOL_TIMEOUT_SECONDS, 5, 120,
        'seconds', '工具与工作区', 'browser_open 单次操作超时时间'),

    # Workspace and uploads
    'workspace_file_max_bytes': _spec(
        'workspace_file_max_bytes', '会话单文件上限', config.WORKSPACE_FILE_MAX_BYTES, 512 * 1024, 64 * 1024 * 1024,
        'bytes', '工具与工作区', '会话文件上传、完成提交与上下文带入的单文件上限'),
    'workspace_commit_max_bytes': _spec(
        'workspace_commit_max_bytes', '完成提交总字节上限', config.WORKSPACE_COMMIT_MAX_BYTES, 4 * 1024 * 1024, 512 * 1024 * 1024,
        'bytes', '工具与工作区', '单次 Turn 完成时写回工作区文件总字节上限'),
    'workspace_commit_max_files': _spec(
        'workspace_commit_max_files', '完成提交文件数上限', config.WORKSPACE_COMMIT_MAX_FILES, 1, 256,
        'files', '工具与工作区', '单次 Turn 完成时写回文件数量上限'),
    'workspace_context_max_bytes': _spec(
        'workspace_context_max_bytes', '上下文带入文件上限', config.WORKSPACE_CONTEXT_MAX_BYTES, 8 * 1024 * 1024, 512 * 1024 * 1024,
        'bytes', '工具与工作区', '新 Turn 从会话/项目文件带入运行时的总字节上限'),
    'project_file_max_bytes': _spec(
        'project_file_max_bytes', '项目单文件上限', config.PROJECT_FILE_MAX_BYTES, 8 * 1024 * 1024, 512 * 1024 * 1024,
        'bytes', '工具与工作区', '项目共享文件单文件字节上限；总量仍受项目配额约束'),
    'tool_session_inputs_max_files': _spec(
        'tool_session_inputs_max_files', '会话输入文件数上限', config.TOOL_SESSION_INPUTS_MAX_FILES, 1, 64,
        'files', '工具与工作区', 'code_run/browser_open 单次引用的会话输入文件数'),
    'tool_output_max_files': _spec(
        'tool_output_max_files', '工具输出文件数上限', config.TOOL_OUTPUT_MAX_FILES, 1, 128,
        'files', '工具与工作区', '工具运行结果写回会话时的文件数量上限'),

    # Capability bindings, knowledge, memory, MCP
    'tool_input_schema_max_bytes': _spec(
        'tool_input_schema_max_bytes', '工具输入 Schema 上限', 50000, 1024, 1000000,
        'bytes', '能力与知识', '单个工具版本 input_schema JSON 字节上限'),
    'tool_versions_per_tool_max': _spec(
        'tool_versions_per_tool_max', '单工具版本数上限', 100, 1, 1000,
        'versions', '能力与知识', '同一工具下的版本数量上限'),
    'tool_bindings_max': _spec(
        'tool_bindings_max', '工具版本绑定上限', 20, 1, 100,
        'items', '能力与知识', '单个 Agent/Runtime 可绑定的工具版本总数'),
    'skill_bindings_max': _spec(
        'skill_bindings_max', '技能版本绑定上限', 100, 1, 500,
        'items', '能力与知识', '单个 Agent/Runtime 可绑定的技能版本总数'),
    'mcp_servers_max': _spec(
        'mcp_servers_max', '外部 MCP 服务上限', 10, 1, 50,
        'services', '能力与知识', '单个 Agent/Runtime 可绑定的外部 MCP 服务数'),
    'mcp_tools_per_server_max': _spec(
        'mcp_tools_per_server_max', '单 MCP 工具上限', 20, 1, 200,
        'tools', '能力与知识', '每个外部 MCP 服务可选工具数量'),
    'delegate_tasks_per_call_max': _spec(
        'delegate_tasks_per_call_max', '单次委派任务数上限', 4, 1, 16,
        'tasks', '能力与知识', 'delegate 一次并行委派的子任务数量'),
    'mcp_calls_per_turn_max': _spec(
        'mcp_calls_per_turn_max', '每轮 MCP 调用上限', 8, 1, 64,
        'calls', '能力与知识', '单个 Turn 允许的 MCP 调用总次数'),
    'mcp_response_max_bytes': _spec(
        'mcp_response_max_bytes', 'MCP 响应上限', 1024 * 1024, 64 * 1024, 16 * 1024 * 1024,
        'bytes', '能力与知识', '外部 MCP 单次响应字节上限'),
    'mcp_timeout_seconds': _spec(
        'mcp_timeout_seconds', 'MCP 默认超时', config.MCP_TIMEOUT_SECONDS, 3, 60,
        'seconds', '能力与知识', '新建外部 MCP 服务默认超时时间'),
    'mcp_headers_max': _spec(
        'mcp_headers_max', 'MCP 认证 Header 上限', 20, 0, 64,
        'headers', '能力与知识', '外部 MCP 服务认证 Header 数量'),
    'knowledge_bases_max': _spec(
        'knowledge_bases_max', '知识库绑定上限', 50, 1, 100,
        'bases', '能力与知识', '单个 Agent/Runtime 可绑定的知识库数量'),
    'knowledge_bindings_max': _spec(
        'knowledge_bindings_max', '知识版本展开上限', 500, 100, 5000,
        'versions', '能力与知识', '按知识库绑定后展开的文档版本快照总上限'),
    'knowledge_docs_per_base': _spec(
        'knowledge_docs_per_base', '单知识库文档上限', 200, 1, 5000,
        'documents', '能力与知识', '每个知识库可容纳的 ACTIVE 文档数'),
    'knowledge_base_max_bytes': _spec(
        'knowledge_base_max_bytes', '单知识库容量上限', 200 * 1024 * 1024, 1024 * 1024, 10 * 1024 * 1024 * 1024,
        'bytes', '能力与知识', '单个知识库所有文档总字节数'),
    'knowledge_upload_max_bytes': _spec(
        'knowledge_upload_max_bytes', '知识库单文件上传上限', 10 * 1024 * 1024, 1024 * 1024, 200 * 1024 * 1024,
        'bytes', '能力与知识', '知识库文档上传单文件字节数'),
    'knowledge_parse_max_chars': _spec(
        'knowledge_parse_max_chars', '知识库解析文本上限', 2000000, 100000, 10000000,
        'chars', '能力与知识', '单个知识文档解析后的文字字符数'),
    'knowledge_chunk_max': _spec(
        'knowledge_chunk_max', '单文档最大分块数', 500, 50, 5000,
        'chunks', '能力与知识', '单文档向量化分块上限；超出会标记 truncated/omitted_chunks'),
    'knowledge_document_content_max_bytes': _spec(
        'knowledge_document_content_max_bytes', '知识文档文本上限', 500000, 10000, 5 * 1024 * 1024,
        'bytes', '能力与知识', '直接创建/更新知识文档的文本字节上限'),
    'memory_keys_max': _spec(
        'memory_keys_max', 'Memory 键数上限', 32, 1, 1000,
        'keys', '能力与知识', '同一 Memory scope 的 ACTIVE key 数'),
    'memory_value_max_bytes': _spec(
        'memory_value_max_bytes', 'Memory 单值上限', 32768, 1024, 1024 * 1024,
        'bytes', '能力与知识', '单条 Memory value 字节数'),
    'skill_versions_per_skill_max': _spec(
        'skill_versions_per_skill_max', '单技能版本数上限', 100, 1, 1000,
        'versions', '能力与知识', '同一技能下的版本数量上限'),
    'knowledge_versions_per_document_max': _spec(
        'knowledge_versions_per_document_max', '单文档版本数上限', 100, 1, 1000,
        'versions', '能力与知识', '同一知识文档下的版本数量上限'),
    'skill_content_max_bytes': _spec(
        'skill_content_max_bytes', '技能内容上限', config.SKILL_CONTENT_MAX_BYTES, 4000, 1000000,
        'bytes', '能力与知识', '技能 instructions 字节数'),
    'skill_parameters_max_bytes': _spec(
        'skill_parameters_max_bytes', '技能参数 Schema 上限', config.SKILL_PARAMETERS_MAX_BYTES, 1024, 1000000,
        'bytes', '能力与知识', '技能参数 JSON Schema 字节数'),
    'skill_package_max_bytes': _spec(
        'skill_package_max_bytes', '技能包大小上限', config.SKILL_PACKAGE_MAX_BYTES, 262144, 100 * 1024 * 1024,
        'bytes', '能力与知识', '技能包 ZIP/展开文件总字节数'),
    'skill_metadata_max_bytes': _spec(
        'skill_metadata_max_bytes', '技能元数据上限', 256 * 1024, 1024, 4 * 1024 * 1024,
        'bytes', '能力与知识', 'skill.json / SKILL.md 单文件字节上限'),
    'skill_package_max_files': _spec(
        'skill_package_max_files', '技能包文件数上限', config.SKILL_PACKAGE_MAX_FILES, 1, 1000,
        'files', '能力与知识', '技能包文件数量上限'),

    # Policy
    # Runtime, BYO, and workspace history
    'file_versions_per_file_max': _spec(
        'file_versions_per_file_max', '单文件历史版本上限', 100, 1, 1000,
        'versions', '策略与治理', '同一会话文件保留的历史版本数量'),
    'runtime_environment_max_keys': _spec(
        'runtime_environment_max_keys', 'Runtime 环境变量数上限', 50, 0, 500,
        'keys', '策略与治理', 'Runtime runtime_config.environment 的 key 数量'),
    'byo_source_max_bytes': _spec(
        'byo_source_max_bytes', 'BYO 源码上限', 65536, 1024, 1024 * 1024,
        'bytes', '策略与治理', 'BYO Python agent.py 源码字节数'),
    'app_ui_allowed_origins_max': _spec(
        'app_ui_allowed_origins_max', '应用 UI 来源上限', 50, 1, 500,
        'origins', '策略与治理', '应用 UI profile 允许的跨域 Origin 数量'),

    'policy_rules_max': _spec(
        'policy_rules_max', '策略集规则数上限', 200, 1, 2000,
        'rules', '策略与治理', '单个策略版本可包含的规则数量'),
    'policy_list_items_max': _spec(
        'policy_list_items_max', '规则列表项上限', 50, 1, 500,
        'items', '策略与治理', '单条策略规则的 actions/tools/roles 列表项上限'),
}


def _effective_tenant(tenant_id=None):
    from provider.task_ledger import _effective_tenant as resolve_tenant
    return resolve_tenant(tenant_id)


def defaults(keys=None):
    selected = [key for key in (keys or LIMIT_SPECS) if key in LIMIT_SPECS]
    return {key: LIMIT_SPECS[key].default for key in selected}


def _apply(values, rows):
    for row in rows or []:
        try:
            key, value = row[0], int(row[1])
        except (TypeError, ValueError, IndexError):
            continue
        if key in values:
            values[key] = value


def resolve(ledger, tenant_id=None, keys=None):
    """Return effective values: spec default < platform override < tenant override."""
    values = defaults(keys)
    if ledger is None or not values:
        return values
    tenant = _effective_tenant(tenant_id)
    try:
        try:
            ctx = ledger._tx(tenant=tenant)
        except TypeError:
            ctx = ledger._tx()
        with ctx as con:
            _apply(values, con.run("SELECT key,value FROM platform_limits"))
            _apply(values, con.run(
                "SELECT key,value FROM tenant_limits WHERE tenant_id=:t", t=tenant))
    except Exception:
        log.debug("limits resolve fell back to defaults", exc_info=True)
    return values


def get(ledger, key, tenant_id=None):
    return resolve(ledger, tenant_id=tenant_id, keys=[key]).get(
        key, LIMIT_SPECS[key].default if key in LIMIT_SPECS else None)


def _platform_overrides(ledger):
    if ledger is None:
        return {}
    try:
        with ledger._tx(privileged=True) as con:
            return {row[0]: int(row[1]) for row in con.run(
                "SELECT key,value FROM platform_limits")}
    except Exception:
        log.debug("platform limits read skipped", exc_info=True)
        return {}


def _tenant_overrides(ledger, tenant_id):
    if ledger is None:
        return {}
    try:
        with ledger._tx(privileged=True) as con:
            return {row[0]: int(row[1]) for row in con.run(
                "SELECT key,value FROM tenant_limits WHERE tenant_id=:t",
                t=tenant_id)}
    except Exception:
        log.debug("tenant limits read skipped", exc_info=True)
        return {}


def _item(key, spec, limit, default, override, platform_limit=None, tenant_id=None):
    item = {
        'key': key, 'label': spec.label, 'description': spec.description,
        'group': spec.group, 'unit': spec.unit, 'default': default,
        'limit': limit, 'override': override, 'min': spec.minimum,
        'max': spec.maximum,
    }
    if platform_limit is not None:
        item['platform_limit'] = platform_limit
    if tenant_id is not None:
        item['tenant_id'] = tenant_id
    return item


def platform_view(ledger):
    overrides = _platform_overrides(ledger)
    items = []
    for key, spec in LIMIT_SPECS.items():
        override = key in overrides
        items.append(_item(key, spec, overrides.get(key, spec.default),
                           spec.default, override))
    return {'items': items}


def tenant_view(ledger, tenant_id):
    platform = _platform_overrides(ledger)
    overrides = _tenant_overrides(ledger, tenant_id)
    items = []
    for key, spec in LIMIT_SPECS.items():
        platform_limit = platform.get(key, spec.default)
        override = key in overrides
        items.append(_item(key, spec, overrides.get(key, platform_limit),
                           spec.default, override, platform_limit, tenant_id))
    return {'tenant_id': tenant_id, 'items': items}


def _clean_updates(updates):
    if not isinstance(updates, dict) or not updates:
        raise ValueError("limit updates required")
    cleaned = {}
    for key, value in updates.items():
        if key not in LIMIT_SPECS:
            raise ValueError("unknown limit key: %s" % key)
        spec = LIMIT_SPECS[key]
        if value is None:
            cleaned[key] = None
            continue
        try:
            value = int(value)
        except (TypeError, ValueError):
            raise ValueError("%s must be an integer" % key) from None
        if not spec.minimum <= value <= spec.maximum:
            raise ValueError("%s must be %d-%d" % (key, spec.minimum, spec.maximum))
        cleaned[key] = value
    return cleaned


def set_platform_limits(ledger, updates, actor=None):
    cleaned = _clean_updates(updates)
    with ledger._tx(privileged=True) as con:
        for key, value in cleaned.items():
            spec = LIMIT_SPECS[key]
            if value is None or value == spec.default:
                con.run("DELETE FROM platform_limits WHERE key=:k", k=key)
            else:
                con.run(
                    """INSERT INTO platform_limits(key,value,updated_by,updated_at)
                       VALUES(:k,:v,:a,now())
                       ON CONFLICT (key) DO UPDATE SET
                         value=EXCLUDED.value, updated_by=EXCLUDED.updated_by,
                         updated_at=now()""",
                    k=key, v=value, a=str(actor or '')[:120])
    return platform_view(ledger)


def set_tenant_limits(ledger, tenant_id, updates, actor=None):
    cleaned = _clean_updates(updates)
    platform = _platform_overrides(ledger)
    with ledger._tx(privileged=True) as con:
        exists = con.run(
            "SELECT 1 FROM tenants WHERE id=:t AND state='ACTIVE'", t=tenant_id)
        if not exists:
            raise ValueError("tenant not found")
        for key, value in cleaned.items():
            platform_limit = platform.get(key, LIMIT_SPECS[key].default)
            if value is None or value == platform_limit:
                con.run("DELETE FROM tenant_limits WHERE tenant_id=:t AND key=:k",
                        t=tenant_id, k=key)
            else:
                con.run(
                    """INSERT INTO tenant_limits(tenant_id,key,value,updated_by,updated_at)
                       VALUES(:t,:k,:v,:a,now())
                       ON CONFLICT (tenant_id,key) DO UPDATE SET
                         value=EXCLUDED.value, updated_by=EXCLUDED.updated_by,
                         updated_at=now()""",
                    t=tenant_id, k=key, v=value, a=str(actor or '')[:120])
    return tenant_view(ledger, tenant_id)
