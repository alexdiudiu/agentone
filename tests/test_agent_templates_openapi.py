"""Starter templates and OpenAPI document shape."""

from agentone import agent_templates, openapi


def test_templates_are_seeded_and_lookup_works():
    assert len(agent_templates.TEMPLATES) >= 3
    for template in agent_templates.TEMPLATES:
        assert template["id"] and template["name"]
        assert template["runtime_kind"] in ("container", "cube", "vm")
        assert isinstance(template.get("capabilities"), dict)
    assert agent_templates.get("kb-qa")["name"]
    assert agent_templates.get("missing") is None


def test_openapi_covers_core_paths_and_bearer_auth():
    spec = openapi.spec()
    assert spec["openapi"].startswith("3.")
    assert "BearerAuth" in spec["components"]["securitySchemes"]
    paths = spec["paths"]
    for required in ("/api/agents", "/api/knowledge/search", "/api/mcp/servers",
                     "/api/quotas", "/api/agent-templates"):
        assert required in paths
    assert paths["/api/agents"]["post"]["summary"]
