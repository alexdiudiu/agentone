> 历史快照：2026-11-21 仓库整理前的单机入口。仅供产品语义与旧版复用参考；不代表四节点集群状态，不按本文命令部署当前平台。当前入口见 [根 README](../../README.md)。

# Agent One

Agent One 是面向企业级 Agent 运行平台的验证项目。开发者围绕 Agent 配置能力、发布版本和调用服务，管理员维护 Provider、沙箱模板和固定能力服务。当前验证环境为可信内网、单机、低并发部署。

## 当前版本

**v0.4.0-rc.1** 已部署到[内网控制台](http://192.168.12.215:18180/console/v2/)，数据库 schema 为 22，保留原账户与数据。根目录 `VERSION` 记录稳定基线 v0.3.0，候选包在打包时写入候选版本标识。

- **开发者**可使用配置式 Standard Loop 或代码式 BYO Agent，选择 Harness 能力，复用已版本化的 Harness 定义，将发布版本部署为稳定 Endpoint。已有会话继续使用创建时绑定的部署版本。
- **管理员**可维护 Provider 和模板。平台支持 VM、MicroVM、Container，按能力和模板分配主沙箱与 Browser、代码等子沙箱。运行详情展示执行、调用和资源回收状态。
- **资源装配**支持版本化 Skills、带引用出处的文档知识检索、显式长期 Memory 引用及受控业务 MCP。知识检索采用有界词法匹配，业务 MCP 使用固定只读测试政策。Skills 自动装载适用于 Standard Loop。
- **生命周期**覆盖 Agent 下线和删除、会话关闭和清理，并保留资源归属检查、回收及 Memory 与知识删除后的恢复保护。

594 项工程回归、19 项隔离 DOM 测试以及真实 VM 和模型任务已通过。真实浏览器的双角色和窄屏验收仍待完成，正式 v0.4.0 尚未发布。组织与租户 IAM、SSO、流量治理及计费暂缓。

## 本地预览与测试

在仓库根目录运行。预览会使用临时数据库与合成数据，供体验页面和角色流程。

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r provider/requirements.txt httpx==0.28.1
python -m validation.v04_resources_preview
```

打开[本地预览控制台](http://127.0.0.1:18236/console/v2/)。预览使用合成账户 `developer` 和 `operator`，密码为 `v03-local-preview-password`。预览不启动真实沙箱或发送模型请求。

```bash
PYTHONPATH=. python validation/v04_tests.py
npm ci --prefix validation/ui
npm test --prefix validation/ui
```

## 版本文档

- [v0.4 规划与实施状态](../../docs/v0.4/版本规划与实施状态.md)
- [v0.4 真实运行与候选部署记录](../../docs/v0.4/V4-6-真实运行与候选部署记录.md)
- [v0.3 稳定基线与文档索引](../../docs/v0.3/README.md)
- [v0.2 历史体验与运维手册](../../docs/v0.2/Agent-One-v0.2.0-体验与运维手册.md)
- [v0.1 历史固化记录](../../docs/releases/Agent-One-v0.1.0-版本固化记录.md)
