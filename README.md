# Agent One

当前产品 **v0.2.0** 已完成工程验收并部署到服务器，供开发者/管理员体验。入口：[服务器控制台](http://192.168.12.215:18180/console/v2/)。

- [体验与运维手册](docs/v0.2/Agent-One-v0.2.0-体验与运维手册.md)
- [本版验证与交付记录](docs/v0.2/V2-5-验证与交付记录.md)
- [规划、产品与技术文档](docs/v0.2/README.md)
- [正式浏览器与数据核验](evidence/v02/v25-browser-release-audit.json)

支持配置式标准Loop和代码式BYO Agent、不可变发布、多轮会话、Workspace/Memory/MCP/模型能力，以及下线与独占数据清理。Container/MicroVM/VM统一调度；Container仍需精确版本审核。当前为可信内网、单机、低并发MVP，实际边界与配额见手册。

产品版本与Provider组件字段分别管理。本版schema9，运行代码通过发布revision和固定镜像SHA追踪；Provider健康接口的兼容组件版本字段沿用0.11.0。用户本人实际体验验收尚待反馈，不以工程验收代替用户确认。

v0.1.0（P0–P6）标签、源码/镜像和历史备份继续保留：[v0.1固化记录](docs/releases/Agent-One-v0.1.0-版本固化记录.md)。私有凭据和业务数据库不进入本仓库，源码标签不替代最新应用数据备份。
