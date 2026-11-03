"""Explicitly granted platform metadata API; does not expose user content."""
import functools
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import Field

from .agent_api import Strict
from .agent_domain import Missing, Quota
from .db import Conflict
from .infra_registry import InfraRegistry
from .infra_control import InfraControl
from .products import Denied


class ProviderRegistration(Strict):
    name: str = Field(min_length=1, max_length=80)
    adapter: Literal['local-sandbox-v1']
    config_ref: str = Field(min_length=1, max_length=64)
    runtime_kinds: list[Literal['container', 'microvm', 'vm']] = Field(min_length=1, max_length=3)


class TemplateRegistration(Strict):
    name: str = Field(min_length=1, max_length=64)
    version: str = Field(min_length=1, max_length=64)
    runtime_kind: Literal['container', 'microvm', 'vm']
    purpose: Literal['agent', 'browser', 'code']
    image_digest: str = Field(pattern=r'^sha256:[0-9a-f]{64}$')
    profile_ref: str = Field(min_length=1, max_length=64)
    network_policy: Literal['none', 'restricted']
    cpu: int = Field(ge=1, le=64, strict=True)
    memory_mb: int = Field(ge=128, le=262144, strict=True)


class ProviderAction(Strict):
    action: Literal['verify', 'enable', 'drain', 'disable']
    expected_revision: int = Field(ge=0, strict=True)


class TemplateAction(Strict):
    action: Literal['verify', 'retire']
    expected_revision: int = Field(ge=0, strict=True)


def make_router(store, authenticate):
    router = APIRouter(prefix='/agentone/v3/platform', tags=['Platform infrastructure registry'])
    registry = InfraControl(store)

    def guarded(fn):
        @functools.wraps(fn)
        def call(*args, **kwargs):
            try:
                return fn(*args, **kwargs)
            except Denied:
                raise HTTPException(403, 'Platform permission not granted')
            except Missing:
                raise HTTPException(404, 'Registry resource not found')
            except Conflict as e:
                raise HTTPException(409, str(e))
            except (ValueError, Quota) as e:
                raise HTTPException(422, str(e))
        return call

    @router.get('/configuration')
    @guarded
    def configuration(who=Depends(authenticate)):
        return registry.configuration(who['id'])

    @router.get('/capability-services')
    @guarded
    def capability_services(who=Depends(authenticate)):
        from .capability_services import CapabilityServices
        return CapabilityServices(store).listing(who['id'])

    @router.post('/capability-services/{ref}/actions')
    @guarded
    def service_action(ref:str,payload:ProviderAction,who=Depends(authenticate),key:str=Header(alias='Idempotency-Key')):
        from .capability_services import CapabilityServices
        return CapabilityServices(store).action(who['id'],ref,payload.model_dump(),key)

    @router.post('/providers/{ref}/actions')
    @guarded
    def provider_action(ref: str, payload: ProviderAction, who=Depends(authenticate), key: str = Header(alias='Idempotency-Key', min_length=1, max_length=128)):
        return registry.provider_action(who['id'], ref, payload.model_dump(), key)

    @router.post('/templates/{ref}/actions')
    @guarded
    def template_action(ref: str, payload: TemplateAction, who=Depends(authenticate), key: str = Header(alias='Idempotency-Key', min_length=1, max_length=128)):
        return registry.template_action(who['id'], ref, payload.model_dump(), key)

    @router.get('/providers')
    @guarded
    def providers(who=Depends(authenticate)):
        return registry.providers(who['id'])

    @router.post('/providers', status_code=201)
    @guarded
    def register(payload: ProviderRegistration, who=Depends(authenticate), key: str = Header(alias='Idempotency-Key', min_length=1, max_length=128)):
        return registry.create_provider(who['id'], payload.model_dump(), key)

    @router.get('/providers/{ref}')
    @guarded
    def provider(ref: str, who=Depends(authenticate)):
        return registry.get_provider(who['id'], ref)

    @router.get('/providers/{ref}/templates')
    @guarded
    def templates(ref: str, who=Depends(authenticate)):
        return registry.templates(who['id'], ref)

    @router.post('/providers/{ref}/templates', status_code=201)
    @guarded
    def template_register(ref: str, payload: TemplateRegistration, who=Depends(authenticate), key: str = Header(alias='Idempotency-Key', min_length=1, max_length=128)):
        return registry.create_template(who['id'], ref, payload.model_dump(), key)

    @router.get('/templates/{ref}')
    @guarded
    def template(ref: str, who=Depends(authenticate)):
        return registry.get_template(who['id'], ref)

    return router
