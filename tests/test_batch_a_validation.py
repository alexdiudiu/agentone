"""Validation that runs before any database access (no PostgreSQL needed)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agentone.product import MODE_BYO, MODE_CONFIGURED, ProductError, ProductStore


def store():
    # Validation happens before ledger._tx(), so a ledger is not needed here.
    return ProductStore(None)


def test_draft_and_version_validation():
    product = store()
    for mode, kind in (("other", "container"), (MODE_CONFIGURED, "docker"),
                       (MODE_CONFIGURED, "container"), (MODE_BYO, "container")):
        prompt = "" if mode != MODE_CONFIGURED else ""
        source = "" if mode != MODE_BYO else ""
        try:
            product.save_draft("owner", "agent", mode, kind,
                               system_prompt=prompt, source=source)
        except ProductError:
            pass
        else:
            raise AssertionError("accepted %r/%r" % (mode, kind))


def test_byo_source_limit():
    product = store()
    try:
        product.save_draft("owner", "agent", MODE_BYO, "container",
                           source="x" * 30001)
    except ProductError:
        pass
    else:
        raise AssertionError("accepted oversized BYO source")


def test_configured_requires_instructions():
    product = store()
    try:
        product.create_version("owner", "agent", MODE_CONFIGURED, "container",
                               system_prompt="  ")
    except ProductError:
        pass
    else:
        raise AssertionError("accepted empty instructions")
