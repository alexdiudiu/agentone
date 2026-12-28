import importlib.util
import pathlib
import ssl
from unittest import mock


ROOT = pathlib.Path(__file__).resolve().parent.parent
SERVER = ROOT / "output" / "v73-ops-mcp" / "ops_mcp_server.py"


def load_server():
    with mock.patch("builtins.open", mock.mock_open(read_data="token")), \
            mock.patch.object(ssl, "create_default_context", return_value=None):
        spec = importlib.util.spec_from_file_location("ops_mcp_schema_fixture", SERVER)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module


def test_get_pod_logs_schema_disambiguates_deployment_and_pod():
    server = load_server()
    tool = next(tool for tool in server.TOOLS if tool["name"] == "get_pod_logs")
    props = tool["inputSchema"]["properties"]
    assert "For Deployment logs use the deployment parameter" in tool["description"]
    assert "Prefer this for Deployment logs" in props["deployment"]["description"]
    assert "Do not pass a Deployment name as pod" in props["deployment"]["description"]
    assert "never pass a Deployment name here" in props["pod"]["description"]
    assert "generated suffix" in props["pod"]["description"]


def test_get_pod_logs_falls_back_when_deployment_name_is_passed_as_pod():
    server = load_server()
    calls = []

    def fake_kget(path, params=None, timeout=12):
        calls.append((path, params))
        if path.endswith("/deployments/agentone-api"):
            return {"spec": {"selector": {"matchLabels": {"app": "agentone-api"}}}}
        if path.endswith("/pods/agentone-api"):
            raise RuntimeError('pods "agentone-api" not found')
        if path.endswith("/pods") and params and params.get("labelSelector") == "app=agentone-api":
            return {"items": [{
                "metadata": {"name": "agentone-api-abc123", "creationTimestamp": "1"},
                "status": {"conditions": [{"type": "Ready", "status": "True"}]},
                "spec": {"containers": [{"name": "agentone-api"}]},
            }]}
        raise AssertionError((path, params))

    server.kget = fake_kget
    server._request = lambda path, params=None, timeout=12, raw=False: (200, "line1\nline2")
    result = server.get_pod_logs({
        "namespace": "agentone-system",
        "pod": "agentone-api",
        "tail": 80,
    })
    assert result["deployment"] == "agentone-api"
    assert result["pod"] == "agentone-api-abc123"
    assert result["container"] == "agentone-api"
    assert any(path.endswith("/deployments/agentone-api") for path, _ in calls)


def test_get_pod_logs_prefers_deployment_when_provided():
    server = load_server()
    calls = []

    def fake_kget(path, params=None, timeout=12):
        calls.append((path, params))
        if path.endswith("/deployments/agentone-api"):
            return {"spec": {"selector": {"matchLabels": {"app": "agentone-api"}}}}
        if path.endswith("/pods") and params and params.get("labelSelector") == "app=agentone-api":
            return {"items": [{
                "metadata": {"name": "agentone-api-abc123", "creationTimestamp": "1"},
                "status": {"conditions": [{"type": "Ready", "status": "True"}]},
                "spec": {"containers": [{"name": "agentone-api"}]},
            }]}
        raise AssertionError((path, params))

    server.kget = fake_kget
    server._request = lambda path, params=None, timeout=12, raw=False: (200, "line1")
    result = server.get_pod_logs({
        "namespace": "agentone-system",
        "deployment": "agentone-api",
        "tail": 80,
    })
    assert result["pod"] == "agentone-api-abc123"
    assert not any("/pods/agentone-api" in path for path, _ in calls)
