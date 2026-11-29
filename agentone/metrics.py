"""Minimal in-process metrics for the API.

No exporter dependency: /metrics renders Prometheus text format.  Counters are
per replica; ledger gauges are read at scrape time.
"""
import threading

_lock = threading.Lock()
_requests = {}
_duration_sum = 0.0
_duration_count = 0


def observe(status, seconds):
    global _duration_sum, _duration_count
    with _lock:
        key = int(status)
        _requests[key] = _requests.get(key, 0) + 1
        _duration_sum += float(seconds)
        _duration_count += 1


def _ledger_lines(ledger):
    lines = []
    if ledger is None:
        return lines
    try:
        with ledger._tx() as con:
            for state, count in con.run(
                    "SELECT state,count(*) FROM ledger_jobs GROUP BY state"):
                lines.append('agentone_jobs{state="%s"} %d' % (state, count))
            pending = con.run(
                "SELECT count(*) FROM ledger_jobs "
                "WHERE release_state IN ('PENDING','FAILED')")[0][0]
            lines.append("agentone_jobs_release_pending %d" % pending)
    except Exception:
        lines.append("# ledger metrics unavailable")
    return lines


def _workspace_lines(ledger):
    if ledger is None:
        return []
    try:
        with ledger._tx() as con:
            rows = con.run("SELECT state,count(*) FROM workspace_staging GROUP BY state")
            audits = con.run(
                """SELECT object_count,referenced_count,registered_unreferenced_count,
                          untracked_count,EXTRACT(EPOCH FROM observed_at)
                     FROM workspace_storage_audits WHERE bucket='agentone-turn-artifacts'""")
        lines = ['agentone_workspace_staging_objects{state="%s"} %d' % (state, count)
                 for state, count in rows if state in ('PENDING', 'CLEANUP', 'CLEANED', 'COMMITTED')]
        if audits:
            names = ("objects", "referenced", "registered_unreferenced", "outside_current_database",
                     "observed_timestamp_seconds")
            lines.extend("agentone_workspace_storage_%s %s" % (name, value)
                         for name, value in zip(names, audits[0]))
        return lines
    except Exception:
        return ["# workspace staging metrics unavailable"]


def _pool_lines(ledger):
    if ledger is None:
        return []
    try:
        with ledger._tx() as con:
            rows = con.run("SELECT state,count(*) FROM runtime_pool_entries GROUP BY state")
        counts = dict(rows)
        return ['agentone_runtime_pool_entries{state="%s"} %d' % (state, counts.get(state, 0))
                for state in ('CREATING', 'READY', 'CLAIMED', 'RETIRING', 'RETIRED')]
    except Exception:
        return ["# runtime pool metrics unavailable"]


def render(ledger=None):
    with _lock:
        requests = dict(_requests)
        duration_sum = _duration_sum
        duration_count = _duration_count
    out = [
        "# HELP agentone_http_requests_total HTTP responses by status code.",
        "# TYPE agentone_http_requests_total counter",
    ]
    for status in sorted(requests):
        out.append('agentone_http_requests_total{status="%d"} %d'
                   % (status, requests[status]))
    out += [
        "# HELP agentone_http_request_duration_seconds HTTP request duration.",
        "# TYPE agentone_http_request_duration_seconds summary",
        "agentone_http_request_duration_seconds_sum %.6f" % duration_sum,
        "agentone_http_request_duration_seconds_count %d" % duration_count,
        "# HELP agentone_jobs Ledger jobs by state.",
        "# TYPE agentone_jobs gauge",
    ]
    out += _ledger_lines(ledger)
    out += [
        "# HELP agentone_workspace_staging_objects Registered workspace objects by state.",
        "# TYPE agentone_workspace_staging_objects gauge",
    ]
    out += _workspace_lines(ledger)
    out += [
        "# HELP agentone_runtime_pool_entries Registered single-use pool entries by state.",
        "# TYPE agentone_runtime_pool_entries gauge",
    ]
    out += _pool_lines(ledger)
    return "\n".join(out) + "\n"
