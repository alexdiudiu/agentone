# V4-4A Skills制品核心

2026-11-02。治理扩展继续暂缓。V4-3B浏览器验收仍待地址权限恢复确认，本子阶段独立推进，不将其标记完成。

## 产品约定

作者在自己的资源范围内保存技能说明、发布不可变版本，后续在Harness中显式选择版本。Skills描述任务方法，不授予工具、网络、Memory或Provider权限。采用[Agent Skills规范](https://agentskills.io/specification)的最小SKILL.md格式：name、description和Markdown正文；本子阶段由结构化输入生成文件，不导入ZIP、任意YAML、脚本或附件，不宣称完整格式兼容。

本子阶段仅交付Provider API和制品领域层；编辑器、Harness装配、运行时实际装载、业务MCP及服务器部署属于后续子阶段。不能将制品保存成功记为技能已执行。

## 技术契约

- schema20→21只新增skills及skill_versions表，重复初始化保留旧行和文件。根版本与线上schema18不变。
- 技能字段严格为name、description、instructions。name为1–64位小写ASCII字母/数字和单连字符；description为1–1024字符，instructions非空且最多8000 UTF-8字节；规范化JSON总量最多12000字节。服务生成`<name>/SKILL.md`，文件名不接受用户路径。
- 每owner保留16个技能，每技能32个版本；归档计入保留配额。技能草稿CAS revision更新；同revision并发发布只生成一个版本。版本固定内容、版本号、源revision和SHA256；摘要只返回元数据，单版本详情/导出才返回正文。
- 复用register权限管理和读取，发布额外要求publish；权限检查先于幂等回放。平台管理员不绕过owner检查。不新增用户授权，不触发运行。
- 归档禁止更新、发布、新装配；保留版本可读。版本撤销不可逆，保留内容与摘要供历史定位；新装配必须拒绝撤销版本。归档/撤销对已运行任务的策略在运行时装配阶段定义，本子阶段不声称可中止任务。
- 版本SHA256基于规范化内容对象；读取、导出和装配解析均复核摘要。导出返回JSON文件名/媒体类型/文本，不写宿主文件。YAML前置元数据由JSON双引号标量生成，转义Unicode换行，禁止注入额外字段或工具声明。
- API固定前缀`/agentone/v4/skills`：GET/POST集合，GET单技能，POST updates/archive，GET/POST versions，GET versions/{id}及其document，POST versions/{id}/revoke。写入需Idempotency-Key。严格拒绝额外字段和布尔revision。

## 验收

验证不可变版本、CAS/并发/幂等冲突、权限撤销后回放拒绝、跨owner与管理员隔离、归档/撤销保留历史但拒绝新解析、内容篡改、配额/大小/Unicode/元数据注入、重复迁移旧表不变、HTTP认证及字段边界。执行全工程回归，单独记录结果；无需真实模型/VM验证纯制品存储。后续V4-4B接入Harness版本固定和标准循环装载，才验证实际执行。
