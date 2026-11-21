> 历史记录（单机实验室）：本文旧服务器、网络、模板、服务和阶段状态仅作追溯，不代表当前四节点集群。当前入口见 [README](README.md) 和 [集群文档](docs/cluster/README.md)。不要将旧地址、凭据位置或命令用于当前部署。

# 192.168.12.215

SSH user: root. Password is not stored in this file.

## Agent Infra MVP archive (2026-10-21)

Server directory: `/opt/archives/agent-infra-mvp-20261021`

The archive contains source, configuration, docs, a PostgreSQL logical dump,
all six stopped project data volumes, and both custom Docker application images.
All archive files were checked for readability and SHA-256 checks passed before
the old containers, volumes, network, and custom images were removed.
The original project directory is retained as `original-project` in the archive.
See `RESTORE.txt` and `SHA256SUMS` on the server.

This archive includes private application credentials; root-only access is set.
Local second copy was downloaded with explicit user permission and all SHA-256
checks passed at that time. On the P0 inspection of 2026-10-21, the archive was
no longer present in the workspace's `archives/` directory. Its current location
is unknown. The server archive was verified again (all 10 checks passed).
The archives directory remains excluded from Git.

## CubeSandbox installation

Official repository: https://github.com/TencentCloud/CubeSandbox

Installation work directory: `/opt/cubesandbox-install`
Installation log: `/opt/cubesandbox-install/install.log`

A new 200 GiB logical volume `ubuntu-vg/cubesandbox-data` was created from
previously unallocated VG space, formatted as XFS with reflink enabled, and
mounted at `/data/cubelet`. Its UUID entry is saved in `/etc/fstab`; the previous
fstab is saved in the Agent Infra archive directory.

Sandbox network: `10.240.0.0/18` (default overlaps the host LAN).
Installed version: v0.7.3. Installation and the official quickcheck passed.
Dashboard: http://192.168.12.215:12088
API: http://192.168.12.215:3000
Template alias: `code-interpreter`
Template ID: `tpl-89d2341fdf174a0bb6897b13` (READY).

Created a test sandbox in about 66 ms and executed Python via its code
interpreter HTTP API. It returned `2 + 3 = 5` and guest kernel
`6.6.1199-0009-03_2.0.1`. The test sandbox was then destroyed successfully.
All CubeSandbox units were active and the control target is enabled at boot.

Compatibility adjustments: created host group `cube-egress` with GID 8049;
set `CUBE_PROXY_GRPC_PORT=19090` in `.one-click.env` to avoid the existing
Mihomo listener on port 9090.

Dashboard HTML and login route returned HTTP 200; authentication itself was
not tested. The official WebUI guide documents the initial account as
admin/admin: https://docs.cubesandbox.com/guide/webui

## Agent One unified sandbox lab — P0

P0 completed on 2026-10-21. See `docs/P0-基线与复用评估.md` and
`docs/P0-验证与交付记录.md` in this workspace.

New server work directory: `/opt/agent-one-lab`.
Validation source: `/opt/agent-one-lab/validation/p0`.
Evidence: `/opt/agent-one-lab/evidence/p0` and local `evidence/p0`.

Fixed CSV workload passed on a real Container (UID 65532, network none,
read-only rootfs, 512 MiB memory, 1 CPU). Both artifacts were collected and the
temporary container was destroyed; the subsequent Cube quickcheck passed.
QEMU/libvirt are not yet installed. P1 Provider API is not yet implemented.

Located original Agent One definitions (read-only reference):
`/Users/sonelu/Documents/agent infra plane/projects/agentone`.
Its product src is a placeholder, not a verified running product service.

## Agent One unified sandbox lab — P1

P1 completed on 2026-10-21. Provider API listens only on
`http://127.0.0.1:18100` on the server; there is no Agent One UI yet.
Service: `agentone-provider-lab.service` (enabled and active).
API and Worker image: `agentone-provider-lab:e3de1b42e44a5ed7`.
Data: `/var/lib/agent-one-lab`; test identities: `/etc/agent-one-lab/users.json`.
Credentials stay on the server and are not included in evidence.

Validated: identity/ownership, idempotency, capacity-one queue, fixed CSV job,
artifact hashes, cancellation, execution timeout, Worker SIGKILL recovery,
10 sequential successes, binary/path/symlink/size boundaries, and no task
container residue. Remote core tests: 8 passed; real Docker tests: 3 passed.
Cube quickcheck still passed. See `docs/P1-验证与交付记录.md`.
MicroVM and VM integration (P2/P3) are pending.

## Agent One unified sandbox lab — P2

P2 completed on 2026-10-21. Provider v0.2.0 image:
`agentone-provider-lab:7c3e6867b2232cce`.
The same API at server-local `127.0.0.1:18100` supports Container and MicroVM.
MicroVM uses CubeSandbox v0.7.3 and the existing pinned template at
2 CPU / 2000 MiB. Both backends share global task concurrency 1.
The trusted Worker now uses host networking to reach local Cube APIs;
user task isolation policies remain independently enforced.

Validated: same artifact bytes across backends, ownership, concurrent
idempotency, shared queue, cancellation, timeout, SIGKILL recovery,
10 MicroVM successes, binary/path/symlink/size boundaries and no residue.
Remote tests: 13 core + 2 Cube + 3 Docker passed. Cube quickcheck passed;
CubeMaster reported SANDBOX_COUNT=0 at final inspection.

Persistent create intents: `/var/lib/agent-one-lab/cube-intents`.
Uncertain creation keeps capacity reserved until reconciled.
P1 rollback reference: `deploy/p1/.env.p1-baseline` on server; clear all
MicroVM leases before downgrade. See `docs/P2-验证与交付记录.md`.
Traditional VM (P3), Agent One UI and model integration are still pending.

## Agent One unified sandbox lab — P3

P3 completed on 2026-10-21. Provider v0.3.0 image:
`agentone-provider-lab:226b93a8914d69b6`. All three backends are integrated.
VM: QEMU 10.2.1 / libvirt 12.0.0; Ubuntu 24.04 Minimal; 1 vCPU,
768 MiB RAM, 4 GiB sparse qcow2 overlay. No NIC; virtio-serial guest
control runs as UID 1000. Global task concurrency stays 1.
Broker: `agentone-vm-broker.service`, socket `/run/agentone-vm/broker.sock`,
root:10001 0660; only trusted Worker mounts it.

Validated: 10 P3 API groups, 8 Container / 11 MicroVM regression groups,
16 core + 2 VM + 2 Cube + 3 Docker tests, 10 sequential VM successes,
identical three-backend artifact bytes, cancellation, timeout, Worker
SIGKILL recovery and no task/domain/overlay residue. Cube quickcheck OK.
VM creation readiness median 14.56s; queue-to-release median 15.69s
with local image and fresh VM per task.

Base image SHA256:
`b3296484e362ba2e713489a5de6225c719d9500962bde25d15f2f21e512c7658`.
Per-lease VM files: `/var/lib/libvirt/images/agentone/instances`.
Server-only pre-upgrade backup: `backups/provider-pre-p3.sqlite3`.
P2 rollback reference: `deploy/p1/.env.p2-baseline`; release VM leases
before downgrade. See `docs/P3-验证与交付记录.md` and
`deploy/P3-VM运行说明.md`. P4 automatic scheduling and failure matrix,
P5 Agent One UI/model integration and P6 handover remain pending.

## Agent One unified sandbox lab — P4

P4 completed on 2026-10-21. Provider v0.4.0 final image:
`agentone-provider-lab:86eba7f995dea2f8`. Added deterministic auto planning,
isolation requirements, candidate explanations, transactional task budget
admission, queue reasons and admin capacity view. Task budgets: 3 CPU,
3072 MiB; concurrency stays 1; VM stays 1 CPU / 768 MiB / 4 GiB.

Validated: 22 core tests; 5 P4 API groups; 12 real runtime fault groups;
8 Container, 11 MicroVM and 10 VM regression groups. Full baseline matrix
ran on 7b733dab57ac3998; final patch only normalizes default isolation for
legacy idempotency. Final artifact passed core, P4 API, real historical P3
retry and Container API again. See evidence/p4/release-validation.json for
revision attribution. Final Cube quickcheck OK; all task leases released,
no managed Container/MicroVM/VM/overlay residue; services active.

P3 rollback: server deploy/p1/.env.p3-baseline; server-only online database
backup backups/provider-pre-p4.sqlite3 (0600). Cancel pending auto tasks
and release all active leases before downgrade. No schema migration.

Next: P4.5A/B adds minimal BYO contract, persistent Workspace and scoped
Memory/MCP/Model bindings before P5 product integration. These capabilities
are planned, not deployed. See docs/Agent-One-BYO-Agent能力与MVP路线.md,
docs/P4-验证与交付记录.md and deploy/P4-调度与恢复运行说明.md.

## Agent One unified sandbox lab — P4.5A1

A1 platform capability completed on 2026-10-22 (Asia/Shanghai).
Provider v0.5.0 image `agentone-provider-lab:51dd3fc789f6d09e`.
Product prototype API `/agentone/v1`: immutable Agent Version / Service
Revision, owner-scoped bounded Workspace snapshots and revision invocation.
BYO contract is UTF-8 standard-library Python single file, source <=30000
bytes; dedicated kernel required. Workspace: <=8 flat files, <=32000 bytes
each, <=128000 per snapshot, <=1 MiB / 64 snapshots per workspace history.

Validated: 31 core tests, 8 Agent/Workspace API groups, MicroVM -> VM
persistent-file handoff, rollback/cancellation and actual Worker SIGKILL,
CAS/quotas/path/symlink checks and deletion. Existing Container 8 / MicroVM
11 / VM 10 / scheduler 5 API groups and historical idempotency passed.
Final FK check OK, schema max version 2, Cube quickcheck OK; all runtime
leases and task resources released. VM stays 1 CPU / 768 MiB / 4 GiB.

New user code and workspace content are stored in the private SQLite
database. Never copy it as sanitized evidence. Server-only pre-upgrade
backup: backups/provider-pre-p45a.sqlite3 (0600). P4 rollback reference:
deploy/p1/.env.p4-baseline. Resolve all pending BYO jobs before downgrade.

Fixture is examples/agent-contract, not external framework/model proof.
Full P4.5A remains incomplete: A2 will integrate LangGraph with an immutable
dependency profile; real model/MCP/Memory remain P4.5B work. See
docs/P4.5A-验证与交付记录.md, docs/P4.5A2-LangGraph接入验证计划.md and
deploy/p45a/README.md.

## Agent One unified sandbox lab — P4.5A2

Completed 2026-10-22: Provider v0.6.0 image
`agentone-provider-lab:4fe7fb50a6d544c9`, schema max 3. Immutable
langgraph-v1 profile binds LangGraph 1.2.16 and 38 locked wheels. Public
bundle SHA256 0dec3dacce1c617efa997be824d7e943d0fe27b0f3f26f5273d5362700d07696.
Archive /opt/agent-one-lab/dependencies/langgraph-v1.zip, root 0444,
read-only API/Worker mount. Official quickstart source/commit/license
retained in examples/langgraph-agent/upstream. Locked rebuild identical.

Real LangGraph Graph API/tool loop passed in VM and MicroVM; persistent
Workspace results 7 -> 11. Explicit deterministic_stub model; no actual
LLM/MCP or customer production asset acceptance. 38 core tests; A2 5, A1 8,
Container 8, MicroVM 11, VM 10, scheduler 5 API groups passed, plus both
historical CSV and standard-library Agent idempotency retries. Final
health passed, FK clean, no active leases/task instances/VM overlays.
VM remains 1 CPU / 768 MiB / 4 GiB; existing base/template unchanged.

Server-only backup backups/provider-pre-p45a2.sqlite3 (0600), A1 environment
deploy/p1/.env.p45a1-baseline. Old code cannot safely reopen framework
Revisions; stop calls/resolve jobs and select consistent data restore point
before downgrade. No DB/identity copied to local evidence. See
docs/P4.5A2-验证与交付记录.md and deploy/p45a2/README.md. Next P4.5B:
controlled capability transport, scoped bindings, Memory, read-only MCP
and real model connection; product Session/Endpoint/UI remain pending.

## Agent One unified sandbox lab — P4.5B1

Completed 2026-10-22: Provider v0.7.0 image
`agentone-provider-lab:bc5de2943f202036`, additive schema 4. Owner-scoped
Memory namespace and immutable Revision binding (get/put/delete), current
revocation checked per call. Guest-only bounded mailbox over existing
Adapter control: no new guest network access, ports or credentials.
16 calls/execution, value <=1024 JSON bytes, 32 keys/32768 bytes per
namespace; 8 active namespaces/owner, 4096 call history entries/namespace.
Operation, replay response and audit commit atomically. Replaying same
sequence/request never repeats a write. Audit omits key/value.

Real LangGraph Memory fixture ran on VM -> MicroVM, 7 -> 11, without
Workspace commits. Read-only write denied; live revoke denied second
write; cancellation preserved prior committed 19 and blocked later calls.
Namespace deletion cleared documents and prior response content; future
read denied. Memory side effects do not roll back with execution failure.
Model remains deterministic_stub: no actual model/MCP acceptance.

46 core tests; B1 6, A2 5, A1 8, Container 8, MicroVM 11, VM 10, scheduler 5
API groups passed plus both historical request retries. Final health/FK
clean, schema 4, no queued/running tasks, leases, task instances or VM
overlay residue; Cube quickcheck passed. VM unchanged at 1 CPU/768 MiB/4 GiB.
Server-only online backup backups/provider-pre-p45b1.sqlite3 (0600),
schema3 quick_check OK; A2 environment deploy/p1/.env.p45a2-baseline.
Do not let old code run Memory-bound Revisions during downgrade.

Source/runbook: docs/P4.5B1-验证与交付记录.md, deploy/p45b1/README.md.
Next B2 read-only MCP, B3 actual model/secret binding, B4 combined flow
and Session association. Agent One UI/Endpoint/customer asset remain
subsequent product stages. No private DB/Memory/identity exported locally.

## Agent One unified sandbox lab — P4.5B2/B3/B4

Completed 2026-10-22: Provider v0.8.0 final image
`agentone-provider-lab:4a2271586c73a718`, additive schema5. Baseline
`d34c656d07e28c85` passed 53 core tests and full API matrix (59 groups),
plus both historical retries. Final UTF-8/caller-owned system refinement
passed 55 core tests and all six real B2/B3/B4 API groups again; final
real SDK interruption/schema-error/recovery lifecycle checks passed.
Revision coverage is explicit in evidence/p45b2/release-validation.json.

MCP: official mcp==2.3.0, 28 wheel hashes/versions locked, isolated
/opt/mcp-venv, actual protocol 2026-07-28 over stdio. Fixed public read-only
reference catalog runtime-docs-v1; immutable Revision allowlist, live
revoke and per-call execution/lease/owner checks. No arbitrary MCP URL
or command. SDK stdio child has parent-death protection and orphan reaping.

Model: real DeepSeek Anthropic endpoint, exact accepted model name
deepseek-v4-pro[1m]. Server-only /etc/agent-one-lab/model.json,
root:10001 0440; Worker-only read-only mount, no API/guest credentials.
Connection reference restricted to user-a. 512 output tokens, thinking
disabled, <=4 model calls and <=16 combined capability calls/execution.
Model system/messages remain Agent-owned; body/response use bounded UTF-8.
MCP/model PENDING is durable; unknown result never automatically retried.
Revocation/cancel checked again after downstream, already sent requests
may have incurred usage. No secret exported in public evidence/source.

Same real LangGraph Version ran on VM/MicroVM with real model tool_use,
MCP call/tool_result, Memory and explicit Workspace commits in one
persistent owner-scoped Session. State runs 0 -> 1 -> 2. Session owner,
workspace match, busy close, closed-call denial and historical retry
validated. Session is execution association, not automatic chat memory.

Final FK/health/Cube quickcheck OK; no active tasks/leases, runtime
instances/overlays or MCP/model helper/zombie residue. Running Provider
source matches saved source. VM still 1 CPU/768 MiB/4 GiB, no NIC.
Server-only backup backups/provider-pre-p45b234.sqlite3 (0600, schema4,
quick_check OK); B1 environment deploy/p1/.env.p45b1-baseline.
Stop/resolve new capability/session jobs before downgrade; retain new
private data and select consistent restore point. Full restore drill P6.

See docs/P4.5B2-B3-B4-验证与交付记录.md and deploy/p45b2/README.md.
Next P5A: Agent One control UI with registration/publish/invoke,
Session/Workspace/Memory and capability evidence. Customer production
asset/Endpoint/general gateway/secret platform are not yet validated.

## Agent One — P5A1 首个网页体验（2026-10-22）

LAN entry: http://192.168.12.215:18180/console ; unit agentone-console-lab.service.
Independent BFF image agentone-console-lab:p5a1, image ID sha256:e2a689fa7c74457707a71304464dd74016c5b3e6b11857123e9744152dffcce8.
Provider remains 127.0.0.1:18100 / v0.8.0 / 4a2271586c73a718 / schema5; not rebuilt or restarted.
Worker CPU control limit raised live from0.5 to1.0 to avoid official MCP cold-start deadline failures; persistent default in deploy/p1/compose.yaml PROVIDER_WORKER_CPUS. Guest VM remains1CPU/768MiB/4GiB, scheduling budget/concurrency/deadlines unchanged.

Preset source SHA256 3b3f8f9da4cb454f1d173397a5ab73348c1a03f4e35c48c861484e4aeb55fa1b; existing user-a Asset reused (8/8 Assets,30/32 Service Revisions).
Session session-759e56a2690247f2bfa9d1fd02b0333f; workspace ws-bf1c7c40cea442028e5456a5e2350fad; memory mem-3f197ddfdf464f8999ba5e7c016f74ff.
Workspace revision2/runs2 retained for user experience, one Memory document. Six real records retained:2 MCP cold-start failures (resolved),2 successful VM/MicroVM tasks,2 cancellations; canceled tasks called no model. No active leases, managed sandboxes/hypervisors or MCP helpers remain.

Private console config /etc/agent-one-lab/console.json root:10001/0440; separate experience code root-only /etc/agent-one-lab/console-access-code0600, never copy into public artifacts. Model secret is not mounted to BFF. Code and operator runbook deploy/p5a1; do not rerun seed for normal updates or overwrite existing resources. Online backup backups/provider-pre-p5a1-20261022-062828.sqlite3,0600,quick_check ok.

Local docs: docs/P5A1-体验指南.md and docs/P5A1-验证与交付记录.md; evidence/p5a1 contains sanitized audit,10 boundary checks and browser acceptance. P5A1 available for user experience; self-service BYO registration/publish deferred to P5A2.

## Agent One — P5A1.1 trusted Container BYO (2026-10-22)

Current Provider v0.9.0/revision be88458f580b7ab7/schema5, image sha256:29e704037480e1b332a5d7ef22af4dcb8d9254ac3293c9cf4f8b7bac4a616487.
Console image agentone-console-lab:p5a11 / sha256:3ad7192e03bd06df76ade6de868d9549b17457ab42b0fe00bfe06788f8838764. Entry remains http://192.168.12.215:18180/console; original access code and shared Session/Workspace/Memory retained.

Operator approvals: /etc/agent-one-lab/container-trust/catalog.json, root:10001/0440; parent0750. API and Worker read-only directory bind /run/container-trust supports atomic policy replacement. Only production reference version approved after acceptance; bounded user-b fixture approval revoked and its Workspace/Memory content deleted. Metadata journal /etc/agent-one-lab/p5a11-operator.json0600 prevents duplicate resource creation. Do not rerun completed acceptance against deleted test workspace.

Container trusted BYO: pinned existing Python3.12 digest, user65532, network none, RO rootfs, capdropALL, no-new-privileges,CPU1/512MiB/pids64; /workspace tmpfs128MiB explicitlyexec for native extension mmap; /tmp noexec. No host/secret/socket mounts in guest. CSV workspace remains16MiB. VM remains1CPU/768MiB/4GiB. Worker control CPU1, concurrent tasks1/budget3CPU3072MiB unchanged.

Same source/version/dependency, Container→VM→MicroVM each completed real model/MCP and Memory/Workspace continuity. Pre-existing workspace revision4 retained and advanced to7; browser cancellation did not commit or call model.64core+4Docker+9APIgroups+11BFF passed; no managed guests, active leases or helper processes remain. Browser desktop/mobile screenshots in output/playwright; evidence/p5a11 contains sanitized results.

Private DB backup backups/provider-pre-p5a11-20261022-074204.sqlite3,0600,quick_check ok; original .env/compose saved in backups/p5a11-*.before*. No schema migration, no user asset deletion; user-a8Assets/31ServiceRevisions. See deploy/p5a11/README.md for rollback, docs/P5A1.1-体验指南.md and docs/P5A1.1-验证与交付记录.md. Next is P5A2 self-service registration/binding/publish.


## 2026-10-22 P5A2 自主注册与发布

Provider0.10.0/revision27ba2b853beeab79/schema6；Console p5a2-8446d35ddc751496。原18180/console与体验码保留，新增“我的 Agent”。运维显式授权lab-builder作者空间，2个注册Agent、3个私有发布；同一码成员共用身份。原参考Workspace7与内容未变，Container仍精确版本审核，Runtime固定Service Revision。

71核心、1组HTTP、3组BFF、4项旧契约通过；小VM两轮真实LangGraph+模型+MCP/状态接续；网页上传/发布/调用/丢响应幂等确认/取消/窄屏通过。用户重启后，provider/console/vm-broker均active+enabled，数据保留、健康与无残留复核通过。

升级前SQLite备份 `/opt/agent-one-lab/backups/provider-pre-p5a2.sqlite3`，0600；私有配置备份p5a2-*.before均仅在服务器。源码/公开证据归档与镜像校验见 deploy/p5a2/RELEASE.json，后续重启不要重跑配置或旧验收初始化脚本。交付详见 docs/P5A2-验证与交付记录.md。


## 2026-10-23 P5B CSV报告Agent交付

Provider0.11.0/c784517937ae158b/schema6，Console p5b-1ea2a16fa3246cd1。新增workspace_write明确授权、CSV上传和当前Workspace四文件纯文本下载。Agent源码 examples/csv-report-agent/agent.py，为用户选定业务型参考Agent，非客户生产代码；真实模型自主调用guest本地summarize_csv，框架/网络/Container策略未扩展。

产品agent-1e1eba0ca3224d3fb78f35fb408d8fd4，发布pub-49e088974e6f438b8b120c5eaae9f7c8，网页选择“CSV 报告助手 · vm”。VM768MiB默认；MicroVM交叉验收Revision共用Workspace/Memory/Session。77核心、1组HTTP、5组BFF、3次API+2次网页分析、非法CSV失败、RUNNING取消及恢复、报告下载SHA与窄屏通过。当前成功记录5、Workspace11、4行amount450，原4个Workspace不变、0活动资源。

私有备份 /opt/agent-one-lab/backups/provider-pre-p5b.sqlite3；users/env/compose备份p5b-*.before只留服务器。最终源码/证据归档及镜像见 deploy/p5b/RELEASE.json。旧验收脚本有历史基线断言，禁止重置用户数据迁就测试；恢复验收使用现有journal/固定key避免重复模型费用。


## 2026-10-23 P6 回归、恢复与交接完成

P5B固定镜像/schema6未变。独立p6-check完成真实三后端一致性、排队/取消/超时/幂等、Worker进程崩溃自动恢复、CSV真实模型闭环；77核心及3模型故障注入通过。私有完整备份 /opt/agent-one-lab/backups/p6-full，恢复副本 /opt/agent-one-lab/recovery/p6-drill，均仅服务器保存。835文件/25业务表一致、离线镜像load、恢复后实际Agent接续通过。整机重启boot_id变化，三个unit active/enabled，CSV Workspace/Memory接续；重启后网络中断经用户确认恢复，不宣称无人值守网络恢复。原5个Workspace未变，0活动租约/真实实例。

交接见 docs/P6-验证与交付记录.md、docs/P6-备份恢复操作手册.md、docs/P6-演示与交接手册.md，源码/镜像清单 deploy/p6/RELEASE.json。P6脚本不是重复初始化工具，不换key重跑已完成模型验收、不重置用户数据。单机MVP收口，后续基于体验反馈另定优先级，外部生产Agent/生产身份/异地容灾仍需独立验收。
