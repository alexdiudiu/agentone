# V3-3C 独立代码执行与受控远程 MCP

2026-10-28。承接 Browser 收口，保持 v0.3 原目标：主 Agent 使用用途不同的独立能力模板；真实调用、预算、权限、取消和恢复可追踪。长期 Memory 和生命周期仍在 V3-4/V3-5。

## 用户结果与范围

管理员提供已验证的代码模板，普通作者通过 Harness 显式选择 execute 操作。平台在独立的临时代码环境执行有界 Python 标准库程序，返回有界文本结果，主 Agent 再经已有 Workspace 写入接口持久回传；不自动导入业务目录。代码输出与 Browser 内容一样是不可信数据，不能授予权限。

受控远程 MCP 使用管理员固定的连接和工具目录，作者只能选择获准工具。凭据由 host 连接持有，不进入 guest、前端、产物或普通日志。不得允许 guest 自选服务地址、凭据或任意工具。真实调用、撤权、超时和未知结果需独立验证。

## 分阶段出口

1. C1 代码运行时：固定现有 Python 镜像，代码专用 profile，1CPU/512MiB；非root、无网络、只读根、无bind mount、drop ALL、no-new-privileges、64进程、受限tmpfs。每租约只执行一次；源码最多8192 UTF-8字节；host单调时钟控制执行轮询期限最多10秒（单次Docker RPC另有15秒客户端超时，发生阻塞时总耗时包含RPC及清理），输出截取4096字节且标识截断。取消/超时/正常结束均销毁整个容器，避免派生进程遗留。创建和命令未知不重发。先通过适配器故障/隔离参数测试，保持生产planned；真实环境验收另记。
2. C2 工具/发布/真实执行：接入共享序号和逐次鉴权，发布固定实现与模板，SDK/mailbox/标准Loop映射；真实VM主Agent调用独立代码环境，结果写Workspace。验证取消、超时、恢复和预算。不可凭C1测试声称完成主Agent链。
3. C3 受控远程 MCP：固定连接/目录/授权/调用收据与凭据边界，完成真实调用及拒绝验收。具体连接在实施前按既有基础设施确定，不新增无必要的云厂商。
4. 总验收：主Agent同时使用Browser、代码、Workspace、Memory的组合链；主/子资源预算与取消/超时/重启恢复通过，才关闭V3-3。

## C1 技术契约

复用父子账本的create/reconcile接口，不改schema或默认启用目录。host按租约哈希保存运行意图，文件先落盘fsync再提交Docker exec；锁覆盖提交/轮询/销毁。未知提交保留意图，不重复执行；新进程可销毁确定所有权的容器。实例必须匹配provider、execution、lease、purpose和已知backend ID。不存在但创建仍未知时不宣称creation_settled。

执行通过Docker detached exec并由host轮询，不等待任意代码的同步HTTP输出。固定guest包装器把stdout/stderr写受限文件，host只通过固定安全读取命令读取普通文件前4097字节。命令使用argv/base64，无shell；源码与输出不写审计。host清理整个容器后才返回结果。返回status为completed/timeout；取消抛原异常；其他错误保留未知语义供账本回收。Container为共享内核边界，不能宣称VM级隔离；后续模板可扩展且本版无需每种后端实现代码能力。
