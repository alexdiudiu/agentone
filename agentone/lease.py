"""Cooperative lease checks for long control jobs.

A worker that lost its ledger lease must stop before its next durable write.
Adapters accept an optional guard. A connection binds the check and write
to the same PostgreSQL transaction.
"""


class LeaseLost(RuntimeError):
    pass


def check(guard, connection=None):
    if guard is not None and not (guard() if connection is None else guard(connection)):
        raise LeaseLost("lease lost")
