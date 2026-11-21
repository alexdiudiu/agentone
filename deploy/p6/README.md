> 历史单机部署参考：不是四节点集群的升级入口。当前部署见 [平台说明](../../deploy/phase1/README.md) 与 [集群索引](../../docs/cluster/README.md)。旧脚本按原环境保留，不能对当前节点直接执行。

# P6 operational validation

P6 uses existing immutable P5B images; no new public product feature or schema migration.

1. `configure.py` records current Workspace revisions/hashes, backs up users config, and seeds an explicitly granted p6-check test identity. It must not be used to reset existing resources.
2. `validation/p6_acceptance.py` runs dedicated-owner integration with fixed request keys and a private progress journal. It includes real three-runtime tasks, artifact equality, concurrency/idempotency, queue/cancel/timeout, actual worker SIGKILL and real-model CSV business execution.
3. `backup_restore.py` requires idle state, pauses Console/Provider and creates server-only full backup at backups/p6-full. It verifies every restored file into recovery/p6-drill, loads saved Docker images, probes restored API in a network-none container, then executes one new CSV task with an isolated Worker while production remains paused. Production DB is never replaced.
4. Review public JSON evidence, final live health and real managed runtime inventory. Controlled reboot only after no active/unknown tasks and automatic startup checks.

The private backup/recovery directory contains credentials and user data. Do not copy it to the source workspace or attach it to public evidence. It includes the deployed P5B source archive and P6 operational scripts; the final P6 source/evidence archive is a separate release.

Scope: application-state restoration on the same host with functioning Docker/KVM/Cube backend. VM base and dependency files are checksum-restored; the restored business job uses the existing broker. This does not establish bare-metal rebuilding, Cube MySQL disaster recovery, credential rotation after compromise, off-host/offline backup protection, or production SLA.

A partial backup or existing recovery destination is a deliberate stop condition: inspect it and choose a distinct new drill directory or resume from a verified checkpoint. Do not run destructive cleanup of a partial private backup just to make a test pass. The completed backup is immutable for this rehearsal. Existing historical validation scripts are not onboarding scripts; never rerun them with changed keys to create more model charges or delete user assets to satisfy stale quota assertions.

RPO is the captured maintenance snapshot point. RTO is the measured rehearsal time on this host, with images and backend already available. A real hardware-loss recovery requires additional infrastructure material and off-host backup work.


Completed 2026-10-23: exact public evidence is in evidence/p6. reboot_check.py before was executed once; do not execute it again for this completed journal. after uses a persisted request key. audit.py is read-only and compares the five pre-P6 Workspace baselines; after legitimate user edits, inspect the mismatch rather than resetting user state. Temporary post-reboot LAN unavailability required user confirmation of recovery; the verified result establishes OS reboot, service startup and business continuation, not unattended network recovery.

Handoff: docs/P6-验证与交付记录.md, docs/P6-备份恢复操作手册.md and docs/P6-演示与交接手册.md. RELEASE.json is a sidecar describing the public source archive; it is excluded from that archive to avoid a self-referential hash. Private backup remains on-server and contains the P5B deployed business source; use the separate final P6 source release for current operational tools and handoff documentation.
