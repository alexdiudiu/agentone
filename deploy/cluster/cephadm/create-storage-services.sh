#!/bin/bash
set -euo pipefail
# Run on ebn0001 only, after all twelve approved OSDs are up/in.
ceph osd stat --format json | python3 -c 'import sys,json; x=json.load(sys.stdin); assert x["num_osds"]==12 and x["num_up_osds"]==12 and x["num_in_osds"]==12,x'
ceph osd pool create agentone-rbd 64
ceph osd pool application enable agentone-rbd rbd
cephadm shell -- rbd pool init agentone-rbd
ceph osd pool create agentone-files-metadata 32
ceph osd pool create agentone-files-data 64
ceph fs new agentone-files agentone-files-metadata agentone-files-data
ceph orch apply mds agentone-files --placement='2 ebn0002 ebn0003'
ceph fs subvolumegroup create agentone-files csi
cephadm shell -- radosgw-admin realm create --rgw-realm=agentone --default >/dev/null
cephadm shell -- radosgw-admin zonegroup create --rgw-realm=agentone --rgw-zonegroup=agentone --master --default --endpoints=http://10.34.3.14:8080,http://10.34.3.15:8080 >/dev/null
cephadm shell -- radosgw-admin zone create --rgw-realm=agentone --rgw-zonegroup=agentone --rgw-zone=agentone --master --default --endpoints=http://10.34.3.14:8080,http://10.34.3.15:8080 >/dev/null
cephadm shell -- radosgw-admin period update --rgw-realm=agentone --commit >/dev/null
ceph orch apply -i /root/agentone-ceph-private/rgw-spec.yaml
ceph osd pool ls detail
