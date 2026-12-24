"""v72.2 Cube pool autoscaler unit contracts (no database required)."""
import json
import os
import sys
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agentone import config, warm_pool


def _spec(profile="default", template="tpl-a", fingerprint="fp-a",
          allow_out=("172.16.3.11/32",), **extra):
    value = {
        "name": "cube-" + profile,
        "profile": profile,
        "template": template,
        "template_fingerprint": fingerprint,
        "network": {"allow_internet_access": True,
                    "allow_out": list(allow_out),
                    "deny_out": ["0.0.0.0/0"]},
    }
    value.update(extra)
    return value


def test_pool_specs_isolate_profile_template_and_network():
    raw = json.dumps([
        _spec("default", "tpl-a", "fp-a", ("10.0.0.1/32",)),
        _spec("large", "tpl-a", "fp-a", ("10.0.0.1/32",)),
        _spec("gpu", "tpl-b", "fp-b", ("10.0.0.2/32",)),
    ])
    with mock.patch.object(config, "CUBE_POOL_AUTOSCALE", True), \
            mock.patch.object(config, "CUBE_POOL_SPECS", raw):
        specs = warm_pool.pool_specs()
        assert warm_pool.autoscale_enabled() is True
        assert len(specs) == 3
        keys = {item["key"] for item in specs}
        assert len(keys) == 3
        default = warm_pool.spec_for_job({"pool_profile": "default",
                                          "template": "tpl-a"})
        large = warm_pool.spec_for_job({"pool_profile": "large",
                                        "template": "tpl-a"})
        gpu = warm_pool.spec_for_job({"pool_profile": "gpu",
                                      "template": "tpl-b"})
        assert default["key"] != large["key"] != gpu["key"]
        assert large["template"] == "tpl-a"
        assert gpu["template"] == "tpl-b"
        assert warm_pool.spec_for_job({"pool_profile": "default",
                                       "template": "tpl-b"}) is None
        assert warm_pool.spec_for_job({"pool_profile": "missing",
                                       "template": "tpl-a"}) is None


def test_pool_key_changes_with_template_fingerprint_and_network():
    with mock.patch.object(config, "CUBE_POOL_AUTOSCALE", True):
        with mock.patch.object(config, "CUBE_POOL_SPECS",
                               json.dumps([_spec("default", "tpl-a", "fp-a")])):
            first = warm_pool.pool_specs()[0]["key"]
        with mock.patch.object(config, "CUBE_POOL_SPECS",
                               json.dumps([_spec("default", "tpl-a", "fp-b")])):
            second = warm_pool.pool_specs()[0]["key"]
        with mock.patch.object(config, "CUBE_POOL_SPECS",
                               json.dumps([_spec("default", "tpl-b", "fp-a")])):
            third = warm_pool.pool_specs()[0]["key"]
        with mock.patch.object(config, "CUBE_POOL_SPECS",
                               json.dumps([_spec("default", "tpl-a", "fp-a",
                                                 ("10.0.0.9/32",))])):
            fourth = warm_pool.pool_specs()[0]["key"]
    assert len({first, second, third, fourth}) == 4


def test_duplicate_profile_template_and_invalid_specs_are_rejected():
    raw = json.dumps([
        _spec("default", "tpl-a", "fp-a"),
        _spec("default", "tpl-a", "fp-a"),
        _spec("Bad Profile", "tpl-a", "fp-a"),
        {"name": "missing-fp", "profile": "large", "template": "tpl-a",
         "template_fingerprint": ""},
        _spec("small", "tpl-a", "fp-a", min_replicas=5, max_replicas=2),
    ])
    with mock.patch.object(config, "CUBE_POOL_AUTOSCALE", True), \
            mock.patch.object(config, "CUBE_POOL_SPECS", raw), \
            mock.patch.object(config, "CUBE_POOL_TEMPLATE_FINGERPRINT", ""), \
            mock.patch.object(warm_pool.log, "error"):
        specs = warm_pool.pool_specs()
    assert [item["profile"] for item in specs] == ["default", "small"]
    assert specs[1]["min_replicas"] == 2
    assert specs[1]["max_replicas"] == 2


def test_static_mode_pool_key_and_enabled_unchanged():
    with mock.patch.object(config, "CUBE_POOL_AUTOSCALE", False), \
            mock.patch.object(config, "CUBE_WARM_POOL_TARGET", 1), \
            mock.patch.object(config, "CUBE_POOL_TEMPLATE_FINGERPRINT", "fp-a"):
        assert warm_pool.enabled() is True
        assert warm_pool.pool_key() == warm_pool.pool_specs()[0]["key"]
        assert warm_pool.spec_for_job({"pool_profile": "default"}) is not None
        assert warm_pool.spec_for_job({"pool_profile": "large"}) is None
    with mock.patch.object(config, "CUBE_POOL_AUTOSCALE", False), \
            mock.patch.object(config, "CUBE_WARM_POOL_TARGET", 0), \
            mock.patch.object(config, "CUBE_POOL_TEMPLATE_FINGERPRINT", "fp-a"):
        assert warm_pool.enabled() is False


def test_manager_uses_the_spec_template_for_fingerprint():
    seen = []

    class Adapter:
        def template_fingerprint(self, template=None):
            seen.append(template)
            return "fp-" + str(template)

    manager = warm_pool.CubePoolManager(mock.Mock(), lambda kind, payload: Adapter())
    spec = {"template": "tpl-custom"}
    assert manager._fingerprint(Adapter(), spec) == "fp-tpl-custom"
    assert warm_pool.template_fingerprint(Adapter(), spec) == "fp-tpl-custom"
    assert seen == ["tpl-custom", "tpl-custom"]


def test_cube_runtime_network_metadata_and_duplicate_discovery():
    from agentone.runtime import CubeRuntime

    runtime = object.__new__(CubeRuntime)
    runtime._Sandbox = mock.Mock()
    runtime._Sandbox.create.return_value.sandbox_id = "guest-a"
    runtime._cfg = object()
    runtime._data_envs = {}
    spec = {
        "fence": 7, "template": "tpl-a", "pool_key": "pool-key-a",
        "network": {"allow_internet_access": True,
                    "allow_out": ["10.0.0.9/32"],
                    "deny_out": ["0.0.0.0/0"]},
    }
    assert runtime.create_pool("pool-job", "platform:warm-pool", spec) == "guest-a"
    kwargs = runtime._Sandbox.create.call_args.kwargs
    assert kwargs["template"] == "tpl-a"
    assert kwargs["network"] == spec["network"]
    assert kwargs["metadata"]["agentone.pool_job"] == "pool-job"
    assert kwargs["metadata"]["agentone.pool_key"] == "pool-key-a"
    assert kwargs["metadata"]["agentone.template"] == "tpl-a"
    assert "agentone.job" not in kwargs["metadata"]

    runtime._Sandbox.list.return_value = [
        {"sandboxID": "foreign", "metadata": {"agentone.pool_job": "other"}},
        {"sandboxID": "dup-1", "metadata": {"agentone.pool_job": "pool-job"}},
        {"sandboxID": "dup-2", "metadata": {"agentone.pool_job": "pool-job"}},
    ]
    assert runtime.find_all_by_job("pool-job") == ["dup-1", "dup-2"]
    assert runtime.find_by_job("pool-job") == "dup-1"

    runtime.template_fingerprint = CubeRuntime.template_fingerprint.__get__(
        runtime, CubeRuntime)
    fake_template = SimpleNamespace(get=mock.Mock(return_value=SimpleNamespace(
        status="READY", template_id="tpl-a", version="v1", image_info="",
        job_id="b", cpu_count=0, memory_mb=0, create_request={})))
    with mock.patch.dict(sys.modules, {"cubesandbox": SimpleNamespace(
            Template=fake_template)}):
        runtime.template_fingerprint("tpl-a")
    assert fake_template.get.call_args.args[0] == "tpl-a"
