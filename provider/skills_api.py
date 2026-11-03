"""Owner-scoped skill artifacts; this router never executes skill instructions."""
import functools

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import Field

from .agent_api import Strict
from .agent_domain import Missing, Quota
from .db import Conflict
from .products import Denied
from .skills import Skills


class SkillInput(Strict):
    name: str = Field(min_length=1, max_length=64, strict=True)
    description: str = Field(min_length=1, max_length=1024, strict=True)
    instructions: str = Field(min_length=1, max_length=8000, strict=True)


class Revision(Strict):
    expected_revision: int = Field(ge=0, lt=2**63-1, strict=True)


class Update(SkillInput, Revision):
    pass


class Empty(Strict):
    pass


def make_router(store, authenticate):
    router = APIRouter(prefix='/agentone/v4/skills', tags=['Private skill artifacts'])
    skills = Skills(store)

    def guarded(fn):
        @functools.wraps(fn)
        def call(*args, **kwargs):
            try:
                return fn(*args, **kwargs)
            except Denied:
                raise HTTPException(403, 'Skill permission not granted')
            except Missing:
                raise HTTPException(404, 'Skill resource not found')
            except Conflict as error:
                raise HTTPException(409, str(error))
            except Quota as error:
                raise HTTPException(429, str(error))
            except (ValueError, UnicodeError) as error:
                raise HTTPException(422, str(error))
        return call

    @router.get('')
    @guarded
    def listing(who=Depends(authenticate)):
        return skills.listing(who['id'])

    @router.post('', status_code=201)
    @guarded
    def create(payload: SkillInput, key: str = Header(alias='Idempotency-Key'), who=Depends(authenticate)):
        return skills.create(who['id'], payload.model_dump(), key)

    @router.get('/versions/{ref}')
    @guarded
    def version(ref: str, who=Depends(authenticate)):
        return skills.version(who['id'], ref)

    @router.get('/versions/{ref}/document')
    @guarded
    def document(ref: str, who=Depends(authenticate)):
        return skills.document(who['id'], ref)

    @router.post('/versions/{ref}/revoke')
    @guarded
    def revoke(ref: str, payload: Empty, key: str = Header(alias='Idempotency-Key'), who=Depends(authenticate)):
        return skills.revoke(who['id'], ref, key)

    @router.get('/{ref}')
    @guarded
    def get(ref: str, who=Depends(authenticate)):
        return skills.get(who['id'], ref)

    @router.post('/{ref}/updates')
    @guarded
    def update(ref: str, payload: Update, key: str = Header(alias='Idempotency-Key'), who=Depends(authenticate)):
        body = payload.model_dump(); expected = body.pop('expected_revision')
        return skills.update(who['id'], ref, expected, body, key)

    @router.get('/{ref}/versions')
    @guarded
    def versions(ref: str, who=Depends(authenticate)):
        return skills.versions(who['id'], ref)

    @router.post('/{ref}/versions', status_code=201)
    @guarded
    def publish(ref: str, payload: Revision, key: str = Header(alias='Idempotency-Key'), who=Depends(authenticate)):
        return skills.publish(who['id'], ref, payload.expected_revision, key)

    @router.post('/{ref}/archive')
    @guarded
    def archive(ref: str, payload: Revision, key: str = Header(alias='Idempotency-Key'), who=Depends(authenticate)):
        return skills.archive(who['id'], ref, payload.expected_revision, key)

    return router
