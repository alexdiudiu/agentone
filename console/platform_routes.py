"""Platform BFF: Console role AND upstream explicit grant, ordinary owner token."""
import re

from fastapi import APIRouter, Depends, HTTPException, Request

from .request_journal import RequestJournal
from .v2_client import UpstreamError

REF = r'[A-Za-z0-9_-]{1,80}'
READ = [r'capability-services',r'configuration', r'providers', rf'providers/{REF}', rf'providers/{REF}/templates', rf'templates/{REF}']
WRITE = [rf'capability-services/{REF}/actions',r'providers', rf'providers/{REF}/templates', rf'providers/{REF}/actions', rf'templates/{REF}/actions']


def make_router(client, authenticate, accounts):
    router = APIRouter(prefix='/console/v2/api/platform')
    journal = RequestJournal(accounts, 'platform_requests')

    def admin(who=Depends(authenticate)):
        if who.role != 'admin':
            raise HTTPException(403, '需要平台管理员角色及显式资源授权')
        return who

    def call(who, path, method='GET', body=None, key=None):
        if client is None:
            raise HTTPException(503, '尚未配置资源连接')
        try:
            return client.call(who, '/agentone/v3/platform/' + path, method, body, key)
        except UpstreamError as e:
            messages = {403: '未获平台管理授权', 404: '平台资源不存在', 409: '状态已变化、资源未回收或原请求冲突，请刷新后检查',
                        422: '配置未通过校验，请检查模板与服务端配置', 503: '资源连接中断，提交结果待确认'}
            raise HTTPException(e.status if e.status in messages else 502, messages.get(e.status, '平台服务响应失败'))
        except PermissionError:
            raise HTTPException(403, '没有有效的普通资源身份')
        except (ValueError, TypeError, OSError):
            raise HTTPException(502, '平台服务响应无效')

    @router.get('/requests')
    def pending(who=Depends(admin)):
        return journal.pending(who)

    @router.post('/requests/{key}/confirm')
    def confirm(key: str, who=Depends(admin)):
        path, body = journal.get(who, key)
        return call(who, path, 'POST', body, key)

    @router.post('/requests/{key}/ack')
    def ack(key: str, who=Depends(admin)):
        journal.acknowledge(who, key)
        return {'ok': True}

    @router.get('/{path:path}')
    def read(path: str, request: Request, who=Depends(admin)):
        if request.query_params or not any(re.fullmatch(rule, path) for rule in READ):
            raise HTTPException(404)
        return call(who, path)

    @router.post('/{path:path}')
    async def write(path: str, request: Request, who=Depends(admin)):
        if request.query_params or not any(re.fullmatch(rule, path) for rule in WRITE):
            raise HTTPException(404)
        try:
            body = await request.json()
        except ValueError:
            raise HTTPException(422, '请求格式无效')
        if type(body) is not dict or set(body) & {'owner', 'user_id', 'token', 'role', 'trusted'}:
            raise HTTPException(422, '请求字段无效')
        key = request.headers.get('idempotency-key', '')
        try:
            journal.reserve(who, key, path, body)
        except (ValueError, TypeError):
            raise HTTPException(422, '请求内容无效')
        try:
            return call(who, path, 'POST', body, key)
        except HTTPException as e:
            if e.status_code in (400, 403, 404, 409, 422, 429):
                journal.acknowledge(who, key)
            raise

    return router
