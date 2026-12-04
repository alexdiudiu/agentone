"""User VPC ledger: VLAN allocation, address pool, idempotent create/release."""
import ipaddress
import uuid

VLAN_MIN, VLAN_MAX = 200, 1000  # trunk scan 2026-11-20: 199-1000 usable
POOL_BASE = (10, 64)  # 10.64.0.0/12 -> 4096 /24s

SCHEMA = """
CREATE TABLE IF NOT EXISTS vpcs (
  id TEXT PRIMARY KEY,
  tenant TEXT NOT NULL,
  name TEXT,
  vlan INT NOT NULL,
  cidr TEXT NOT NULL,
  gateway TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'ACTIVE',
  idempotency_key TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  deleted_at TIMESTAMPTZ
);
ALTER TABLE vpcs ADD COLUMN IF NOT EXISTS generation BIGINT NOT NULL DEFAULT 1;
CREATE UNIQUE INDEX IF NOT EXISTS vpcs_reserved_vlan ON vpcs(vlan) WHERE state <> 'DELETED';
CREATE UNIQUE INDEX IF NOT EXISTS vpcs_reserved_cidr ON vpcs(cidr) WHERE state <> 'DELETED';
CREATE UNIQUE INDEX IF NOT EXISTS vpcs_idem
  ON vpcs(tenant, idempotency_key) WHERE idempotency_key IS NOT NULL;
CREATE TABLE IF NOT EXISTS vpc_grants (
  id TEXT PRIMARY KEY,
  vpc_id TEXT NOT NULL REFERENCES vpcs(id),
  tenant TEXT NOT NULL,
  src_agent TEXT NOT NULL,
  dst_agent TEXT NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE(vpc_id,src_agent,dst_agent)
);
CREATE TABLE IF NOT EXISTS vpc_ips (
  vpc_id TEXT NOT NULL REFERENCES vpcs(id),
  ip TEXT NOT NULL,
  tenant TEXT NOT NULL,
  agent_id TEXT NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY(vpc_id, ip),
  UNIQUE(vpc_id, agent_id)
);
CREATE TABLE IF NOT EXISTS vpc_node_status (
  vpc_id TEXT NOT NULL REFERENCES vpcs(id),
  node TEXT NOT NULL,
  generation BIGINT NOT NULL,
  phase TEXT NOT NULL,
  observed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY(vpc_id,node)
);
"""


def subnet_for(index):
    second = POOL_BASE[1] + index // 256
    third = index % 256
    return "10.%d.%d.0/24" % (second, third), "10.%d.%d.1" % (second, third)


def container_range(cidr):
    """Pool handed to Whereabouts for Container/Pod secondary interfaces.

    Deliberately below the VM pool: Whereabouts keeps its leases in CRs the
    ledger cannot see, so the two pools must never overlap.
    """
    hosts = list(ipaddress.ip_network(cidr).hosts())
    return str(hosts[9]), str(hosts[-128])


def vm_address_pool(cidr):
    """.128-.249: addresses statically configured by the platform for VMs."""
    hosts = list(ipaddress.ip_network(cidr).hosts())
    return [str(h) for h in hosts[-127:-5]]


class VpcLedger:
    def __init__(self, ledger):
        self.ledger = ledger

    def init(self):
        with self.ledger._tx(privileged=True) as con:
            con.run("SELECT pg_advisory_xact_lock(7421)")
            for statement in SCHEMA.strip().split(";\n"):
                if statement.strip():
                    con.run(statement)
            # Tables created after Ledger.init_schema need the same app-role
            # grants; otherwise non-privileged transactions (which SET LOCAL
            # ROLE) fail with "permission denied for table vpcs".
            try:
                from . import tenancy
                tenancy.ensure_app_role(con)
            except ImportError:
                pass

    def allocate(self, tenant, name=None, idempotency_key=None):
        with self.ledger._tx() as con:
            # serialize allocation across replicas
            con.run("SELECT pg_advisory_xact_lock(7421)")
            if idempotency_key:
                rows = con.run(
                    """SELECT id,vlan,cidr,gateway,state FROM vpcs
                        WHERE tenant=:t AND idempotency_key=:k""",
                    t=tenant, k=idempotency_key)
                if rows:
                    return {"id": rows[0][0], "vlan": rows[0][1], "cidr": rows[0][2],
                            "gateway": rows[0][3], "state": rows[0][4], "replayed": True}
            rows = con.run(
                """SELECT v FROM generate_series(:lo::int,:hi::int) v
                    WHERE NOT EXISTS (SELECT 1 FROM vpcs
                                       WHERE state <> 'DELETED' AND vlan=v)
                    ORDER BY v LIMIT 1""", lo=VLAN_MIN, hi=VLAN_MAX)
            if not rows:
                raise RuntimeError("no free VLAN in %d-%d" % (VLAN_MIN, VLAN_MAX))
            vlan = rows[0][0]
            cidr, gateway = subnet_for(vlan - VLAN_MIN)
            vpc_id = str(uuid.uuid4())
            con.run(
                """INSERT INTO vpcs(id,tenant,name,vlan,cidr,gateway,state,idempotency_key)
                   VALUES(:id,:t,:n,:v,:c,:g,'ACTIVE',:k)""",
                id=vpc_id, t=tenant, n=name, v=vlan, c=cidr, g=gateway,
                k=idempotency_key)
            return {"id": vpc_id, "vlan": vlan, "cidr": cidr,
                    "gateway": gateway, "state": "ACTIVE", "replayed": False}

    def list(self, tenant):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT v.id,v.name,v.vlan,v.cidr,v.gateway,v.state,
                          v.created_at,v.deleted_at,v.generation,
                          (SELECT count(*) FROM vpc_node_status s
                            WHERE s.vpc_id=v.id AND s.generation=v.generation
                              AND s.phase='READY') AS ready_nodes
                     FROM vpcs v WHERE v.tenant=:t ORDER BY v.vlan""", t=tenant)
            out = []
            for r in rows:
                out.append({"id": r[0], "name": r[1], "vlan": r[2], "cidr": r[3],
                            "gateway": r[4], "state": r[5],
                            "created_at": r[6], "deleted_at": r[7],
                            "generation": r[8], "ready_nodes": r[9],
                            "ready": r[5] == 'ACTIVE' and r[9] == 4})
            return out

    def get(self, tenant, vpc_id):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT id,name,vlan,cidr,gateway,state FROM vpcs
                    WHERE id=:i AND tenant=:t""", i=vpc_id, t=tenant)
            if not rows:
                return None
            return {"id": rows[0][0], "name": rows[0][1], "vlan": rows[0][2],
                    "cidr": rows[0][3], "gateway": rows[0][4], "state": rows[0][5]}

    def release(self, tenant, vpc_id):
        """Request teardown. VLAN/CIDR stay reserved until data-plane cleanup."""
        with self.ledger._tx() as con:
            rows = con.run(
                """UPDATE vpcs SET state='RELEASING', generation=generation+1
                    WHERE id=:i AND tenant=:t AND state='ACTIVE'
                RETURNING id""", i=vpc_id, t=tenant)
            if rows:
                return True
            rows = con.run(
                "SELECT state FROM vpcs WHERE id=:i AND tenant=:t",
                i=vpc_id, t=tenant)
            return bool(rows and rows[0][0] in ('RELEASING', 'DELETED'))

    def desired(self):
        with self.ledger._tx() as con:
            rows = con.run("SELECT id,vlan,cidr,gateway,state,generation FROM vpcs WHERE state <> 'DELETED'")
            return [dict(zip(('id', 'vlan', 'cidr', 'gateway', 'state', 'generation'), row))
                    for row in rows]

    # ------------------------------------------------------------- grants
    def create_grant(self, tenant, vpc_id, src_agent, dst_agent):
        with self.ledger._tx() as con:
            rows = con.run("""SELECT state FROM vpcs WHERE id=:i AND tenant=:t""",
                           i=vpc_id, t=tenant)
            if not rows or rows[0][0] != 'ACTIVE':
                raise ValueError('VPC is not active for this tenant')
            if src_agent == dst_agent:
                raise ValueError('a grant needs two different agents')
            con.run("""INSERT INTO vpc_grants(id,vpc_id,tenant,src_agent,dst_agent)
                       VALUES(:id,:v,:t,:s,:d)
                       ON CONFLICT(vpc_id,src_agent,dst_agent) DO NOTHING""",
                    id=str(uuid.uuid4()), v=vpc_id, t=tenant,
                    s=src_agent, d=dst_agent)
            rows = con.run("""SELECT id FROM vpc_grants WHERE vpc_id=:v
                              AND src_agent=:s AND dst_agent=:d""",
                           v=vpc_id, s=src_agent, d=dst_agent)
            return rows[0][0]

    def list_grants(self, tenant, vpc_id):
        with self.ledger._tx() as con:
            rows = con.run("""SELECT g.id,g.src_agent,g.dst_agent,g.created_at
                                FROM vpc_grants g JOIN vpcs v ON v.id=g.vpc_id
                               WHERE g.vpc_id=:v AND v.tenant=:t ORDER BY g.created_at""",
                           v=vpc_id, t=tenant)
            return [{"id": r[0], "src_agent": r[1], "dst_agent": r[2],
                     "created_at": r[3]} for r in rows]

    def delete_grant(self, tenant, vpc_id, grant_id):
        with self.ledger._tx() as con:
            rows = con.run("""DELETE FROM vpc_grants g USING vpcs v
                               WHERE g.id=:g AND g.vpc_id=:v AND v.id=g.vpc_id
                                 AND v.tenant=:t RETURNING g.id""",
                           g=grant_id, v=vpc_id, t=tenant)
            return bool(rows)

    def grants_all(self):
        with self.ledger._tx() as con:
            rows = con.run("""SELECT g.vpc_id,g.src_agent,g.dst_agent
                                FROM vpc_grants g JOIN vpcs v ON v.id=g.vpc_id
                               WHERE v.state <> 'DELETED'""")
            return [{"vpc_id": r[0], "src_agent": r[1], "dst_agent": r[2]}
                    for r in rows]

    # ------------------------------------------------------------- VM addresses
    def allocate_ip(self, tenant, vpc_id, agent_id):
        """Stable VPC address for a VM agent (survives task restarts).

        Containers use Whereabouts; VMs are statically configured, so the
        ledger owns their addresses and the two pools are disjoint.
        """
        with self.ledger._tx() as con:
            con.run("SELECT pg_advisory_xact_lock(7423)")
            rows = con.run("SELECT cidr,state FROM vpcs WHERE id=:i AND tenant=:t",
                           i=vpc_id, t=tenant)
            if not rows or rows[0][1] != 'ACTIVE':
                raise ValueError('VPC is not active for this tenant')
            cidr = rows[0][0]
            existing = con.run(
                "SELECT ip FROM vpc_ips WHERE vpc_id=:v AND agent_id=:a",
                v=vpc_id, a=agent_id)
            if existing:
                return existing[0][0]
            taken = {r[0] for r in con.run(
                "SELECT ip FROM vpc_ips WHERE vpc_id=:v", v=vpc_id)}
            for host in vm_address_pool(cidr):
                if host in taken:
                    continue
                con.run("INSERT INTO vpc_ips(vpc_id,ip,tenant,agent_id) "
                        "VALUES(:v,:i,:t,:a)",
                        v=vpc_id, i=host, t=tenant, a=agent_id)
                return host
            raise RuntimeError('VPC VM address pool exhausted')

    def ip_map(self, vpc_id):
        with self.ledger._tx() as con:
            rows = con.run("SELECT agent_id,ip FROM vpc_ips WHERE vpc_id=:v",
                           v=vpc_id)
            return {r[0]: r[1] for r in rows}

    def record_node_status(self, vpc_id, node, generation, phase):
        if node not in ('ebn0001', 'ebn0002', 'ebn0003', 'hci0001'):
            raise ValueError('unregistered network node')
        if phase not in ('READY', 'ABSENT', 'ERROR'):
            raise ValueError('invalid network phase')
        with self.ledger._tx() as con:
            rows = con.run('SELECT generation FROM vpcs WHERE id=:i FOR UPDATE', i=vpc_id)
            if not rows or rows[0][0] != generation:
                return False
            con.run("""INSERT INTO vpc_node_status(vpc_id,node,generation,phase)
                       VALUES(:i,:n,:g,:p) ON CONFLICT(vpc_id,node) DO UPDATE
                       SET generation=excluded.generation,phase=excluded.phase,observed_at=now()""",
                    i=vpc_id, n=node, g=generation, p=phase)
            return True

    def finish_release(self, vpc_id, generation, attachments_absent=False):
        """Controller-only: require fresh cleanup acknowledgement from all four nodes."""
        if attachments_absent is not True:
            return False
        with self.ledger._tx() as con:
            con.run('SELECT pg_advisory_xact_lock(7421)')
            rows = con.run("SELECT state,generation FROM vpcs WHERE id=:i FOR UPDATE", i=vpc_id)
            if not rows or tuple(rows[0]) != ('RELEASING', generation):
                return False
            rows = con.run("""SELECT node FROM vpc_node_status WHERE vpc_id=:i
                              AND generation=:g AND phase='ABSENT'
                              AND observed_at > now()-interval '30 seconds'""", i=vpc_id, g=generation)
            if {row[0] for row in rows} != {'ebn0001', 'ebn0002', 'ebn0003', 'hci0001'}:
                return False
            con.run("UPDATE vpcs SET state='DELETED',deleted_at=now() WHERE id=:i", i=vpc_id)
            con.run("DELETE FROM vpc_ips WHERE vpc_id=:i", i=vpc_id)
            return True
