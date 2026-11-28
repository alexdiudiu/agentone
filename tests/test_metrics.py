"""Prometheus text rendering (no database or cluster required)."""

import contextlib
import unittest

from agentone import metrics


class FakeLedger:
    def __init__(self, rows=None, fail=False):
        self.rows = rows or []
        self.fail = fail

    @contextlib.contextmanager
    def _tx(self):
        if self.fail:
            raise RuntimeError("db down")
        yield self

    def run(self, sql, **params):
        if "GROUP BY state" in sql:
            return self.rows
        if "release_state IN" in sql:
            return [(3,)]
        return []


class MetricsTests(unittest.TestCase):
    def test_render_contains_request_and_job_series(self):
        metrics.observe(200, 0.25)
        metrics.observe(503, 0.5)
        text = metrics.render(FakeLedger(rows=[("QUEUED", 4), ("RUNNING", 2)]))
        self.assertIn('agentone_http_requests_total{status="200"}', text)
        self.assertIn('agentone_http_requests_total{status="503"}', text)
        self.assertIn("agentone_http_request_duration_seconds_count", text)
        self.assertIn('agentone_jobs{state="QUEUED"} 4', text)
        self.assertIn("agentone_jobs_release_pending 3", text)

    def test_ledger_failure_does_not_break_scrape(self):
        text = metrics.render(FakeLedger(fail=True))
        self.assertIn("# ledger metrics unavailable", text)
        self.assertIn("agentone_http_requests_total", text)


if __name__ == "__main__":
    unittest.main()
