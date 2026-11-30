# AgentOne artifacts CephFS

- 文件系统 `agentone-artifacts`（meta/data 池：`cephfs.agentone-artifacts.*`），挂载点 `/data/agentone-artifacts`，5 台 K8s 节点共享。
- 客户端 `client.artifacts`（aes 经典密钥，兼容旧 mount.ceph）：`mon allow r`、`mds allow rw`、`osd allow rw` 到两个池。
- 挂载参数：`name=artifacts,secretfile=/etc/ceph/artifacts.secret,mds_namespace=agentone-artifacts,noatime,_netdev`，已写入 `/etc/fstab`。
- 目录：`materials/{build-artifacts,models,cuda,ollama}`、`nodes/<host>`。
- 迁移：`migrate-materials.sh` 默认 `MODE=move`，rsync --checksum 后逐项校验再删除源；定时器每小时运行，日志 `/var/log/agentone-artifacts-migrate.log`。默认只移动旧镜像 tar 与旧的 `agentone-v4*.????` 构建目录；models/CUDA/ollama 需在 `/etc/agentone-artifacts.list` 中显式启用。
