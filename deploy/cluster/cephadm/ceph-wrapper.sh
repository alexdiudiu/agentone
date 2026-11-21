#!/bin/sh
# Host-managed Ceph administrative CLI. Credentials stay in /etc/ceph.
exec /usr/local/sbin/cephadm shell -- ceph "$@"
