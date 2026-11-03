# V4-4A Skills制品核心交付记录

2026-11-02。Provider制品领域层与HTTP接口完成本地验证。该结果仅覆盖Skills存储、版本与生命周期，不代表Harness装配、真实执行、控制台体验或v0.4服务器部署完成。治理扩展继续暂缓。

## 已交付

新增provider/skills.py、skills_api.py；挂载固定`/agentone/v4/skills`路由。支持owner私有的技能创建/更新、不可变版本发布、版本详情、SKILL.md文档导出、归档与版本撤销。草稿采用revision CAS；同revision并发发布复用同一版本；版本内容有独立SHA256校验，文档另有精确字节SHA256。列表不返回instructions正文。

复用register/publish授权及事务内幂等收据；权限检查先于历史收据回放。技能不能自动增加权限、执行代码或创建运行环境。归档阻止新解析，撤销阻止新版本绑定；历史内容保留。原幂等收据仍是操作发生时的结果，当前生命周期应读取版本详情；未来运行时必须重新核对当前状态，不能据旧收据授权执行。

采用结构化输入生成Agent Skills最小SKILL.md文件；严格slug防止路径输入，前置元数据按双引号标量转义，避免多行/字段注入。没有接收ZIP、任意YAML、可执行脚本或附件，没有增加产品依赖。明确为规范的最小子集，不声称完整导入兼容。

开发数据库schema21，迁移仅新增skills/skill_versions和索引。旧数据重复初始化验证保留。根产品版本及服务器部署保持v0.3基线；本轮未连接服务器或修改生产数据库/镜像。

## 验证证据

- 新增15项针对性测试：版本固定、CAS与幂等冲突、并发发布、owner/管理员隔离、权限撤销、归档/版本撤销、篡改检测、字段/UTF-8边界、元数据转义、配额、重复迁移及真实FastAPI认证请求。
- 全工程567项通过，failures/errors/skipped均0，见evidence/v04/v44a-tests.json和v44a-tests.log；既有会话、Memory、Provider/主子环境、MCP、部署服务、运行关系等回归保留。
- 首轮全量仅3处旧schema20期望失败，已随迁移更新为21并复跑全部通过；初始结果保存在v44a-initial-tests.json/log，未隐藏成成功。
- Python编译检查和git diff --check通过。没有更改前端，本轮未重复既有DOM组件测试，也没有实际浏览器、模型或VM执行。

复现：使用provider/requirements.txt依赖及测试httpx==0.28.1环境，`PYTHONPATH=. python validation/v04_tests.py --report v44a-tests.json`。运行器新增可指定报告文件名，避免覆盖V4-3B历史证据。

## 下一子阶段

V4-4B先定义并实现Harness显式技能版本引用、发布快照和标准循环装载，检验更新技能不改写旧发布、撤销后新任务拒绝、无工具授权提升，再接入作者控制台与实际业务任务验收。业务MCP连接扩展另做子阶段；V4-5知识/Memory资源和V4-6整版部署仍待完成。

V4-3B真实浏览器双角色/窄屏验收仍等待用户确认18236地址权限恢复；本轮未访问拒绝地址或通过其他端口/工具绕过，因此V4-3未标完成。
