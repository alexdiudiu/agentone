"""Built-in starter templates for agent creation (configured mode)."""

TEMPLATES = (
    {
        "id": "csv-analyst",
        "name": "CSV 数据分析",
        "description": "上传 CSV 后使用代码工具统计关键指标，并输出简洁报告。",
        "runtime_kind": "container",
        "system_prompt": (
            "你是数据分析助手。先读取会话工作区的 CSV 文件，用代码工具计算"
            "行数、数值列的合计/最小/最大值；只用计算结果回答，不编造数字。"),
        "capabilities": {"tools": {"code": True}},
    },
    {
        "id": "kb-qa",
        "name": "知识库问答",
        "description": "绑定知识库后，仅依据检索到的文档回答并给出来源。",
        "runtime_kind": "container",
        "system_prompt": (
            "你是知识库问答助手。只依据检索到的知识内容回答；"
            "没有依据时明确说不知道，并列出引用段落。"),
        "capabilities": {},
    },
    {
        "id": "support",
        "name": "客服助手",
        "description": "礼貌、简洁的客服回复，必要时给出下一步操作。",
        "runtime_kind": "container",
        "system_prompt": (
            "你是客服助手。回复礼貌、简洁，先确认问题，再给出可执行的下一步；"
            "不承诺未确认的政策或价格。"),
        "capabilities": {},
    },
)


def get(template_id):
    for template in TEMPLATES:
        if template["id"] == template_id:
            return dict(template)
    return None
