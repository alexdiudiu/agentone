"""Ordinary author discovery; preview has no mutation journal or admin bypass."""
import json
from fastapi import APIRouter, Depends, HTTPException, Request
from .v2_client import UpstreamError


def make_router(client, authenticate):
    router = APIRouter(prefix='/console/v2/api/harness')

    def call(who, path, body=None):
        if client is None:
            raise HTTPException(503,'尚未配置资源连接')
        try:
            return client.call(who,'/agentone/v3/harness/'+path,'GET' if body is None else 'POST',body)
        except UpstreamError as error:
            if error.code in ('RESOURCE_BUDGET_EXCEEDED','MEMORY_NAMESPACE_REQUIRED'):
                hints={'RESOURCE_BUDGET_EXCEEDED':'主环境与能力环境超出平台资源预算，请减少所选能力或联系管理员调整容量','MEMORY_NAMESPACE_REQUIRED':'请先在此 Agent 的长期记忆管理页创建空间，再重新预检'}
                raise HTTPException(error.status,hints[error.code])
            messages={403:'未获接入或能力授权',409:'能力配置或模板状态已变化，请重新预检',422:'Harness 声明、模板或域名策略不兼容',503:'资源连接暂不可用'}
            raise HTTPException(error.status if error.status in messages else 502,messages.get(error.status,'Harness 服务响应失败'))
        except PermissionError:
            raise HTTPException(403,'没有有效资源身份')
        except (ValueError,TypeError,OSError):
            raise HTTPException(502,'Harness 服务响应无效')

    @router.get('/catalog')
    def catalog(who=Depends(authenticate)):
        return call(who,'catalog')

    @router.get('/templates')
    def templates(who=Depends(authenticate)):
        return call(who,'templates')

    @router.get('/managed-templates')
    def managed_templates(who=Depends(authenticate)):
        return call(who,'managed-templates')

    @router.get('/remote-connections')
    def remote_connections(who=Depends(authenticate)):
        return call(who,'remote-connections')

    @router.post('/preview')
    @router.post('/preview-binding')
    async def preview(request:Request,who=Depends(authenticate)):
        try:
            body=await request.json()
            if type(body) is not dict or set(body)&{'owner','user_id','token','role','trusted'}:
                raise ValueError('Invalid declaration')
            json.dumps(body,allow_nan=False)
        except (ValueError,TypeError):
            raise HTTPException(422,'声明字段无效')
        return call(who,'preview-binding' if request.url.path.endswith('/preview-binding') else 'preview',body)

    return router
