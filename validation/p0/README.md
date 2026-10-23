# P0 体检与共同工作负载验证

用途：采集主机与 CubeSandbox 基线，验证固定 CSV 任务可在受限 Container 中执行，保存产物并确认实例清理。不提供统一管理 API，不代表 P1 已完成。

仅在本计划测试服务器运行，需要 Docker 管理权限。脚本不安装软件包或修改既有服务；`--container` 会创建一个随机命名、带 `agentone.stage=p0` 标签的验证容器，最长存活命令为 120 秒，结束后销毁。脚本异常退出或进程被强杀后，按本次名称/标签检查遗留实例。

## 部署与运行

```sh
# 先确认目标目录存在；复制源码，不复制旧配置或凭据。
ssh root@192.168.12.215 'mkdir -p /opt/agent-one-lab/validation'
scp -r validation/p0 root@192.168.12.215:/opt/agent-one-lab/validation/
ssh root@192.168.12.215 \
  'python3 /opt/agent-one-lab/validation/p0/probe.py --output /opt/agent-one-lab/evidence/p0 --container'
```

重复验收请指定不同输出目录，保留历史证据。默认没有 `--container` 时仅收集基线。

## 验证条件

- 固定 Python 镜像摘要已在服务器可用；脚本不隐式下载镜像。
- 容器 UID/GID 为 65532，只读根目录、关闭网络、丢弃 capabilities。
- 512 MiB 内存与含 Swap 上限、1 CPU、64 PID。
- 任务与结果位于有界 tmpfs，不挂宿主目录或 Docker socket。
- 共同任务按金额分组，期望总额 46.25，与 `expected.json` 比较。
- 确认只有 loopback 网络；保存产物 SHA-256。
- finally 中删除本次实例，然后通过 Docker 查询确认不存在。

首次尝试的 `docker cp` 在 Docker 29 只读根目录下失败，证据保留为 `container-probe-first-failure.json`。当前脚本通过来宾进程传入和取回固定文本文件。任意二进制文件、路径穿越和符号链接安全接口属于 P1，未由本脚本证明。

## 输出

`baseline.json`、`container-probe.json` 和 `container-artifacts/`。脚本仅验证固定可信任务，不能作为任意不受信任代码的生产安全证明。
