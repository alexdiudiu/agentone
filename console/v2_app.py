"""Independent V2 identity app factory; legacy console/app.py remains untouched."""
from dataclasses import asdict
from fastapi import FastAPI,HTTPException,Request,Response
from pathlib import Path
from urllib.parse import urlsplit
from fastapi.responses import JSONResponse,FileResponse
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel,ConfigDict,Field,SecretStr
from .accounts import Accounts,AuthenticationError,RateLimited

COOKIE='agentone_v2_session'
CSRF_COOKIE='agentone_v2_csrf'
class Login(BaseModel):
    model_config=ConfigDict(extra='forbid')
    username:str=Field(min_length=3,max_length=64)
    password:SecretStr=Field(min_length=12,max_length=128)

def create_app(accounts:Accounts,origins:tuple[str,...],secure_cookie=True,*,client=None):
    if not origins:raise ValueError('Explicit origins required')
    for origin in origins:
        u=urlsplit(origin)
        if u.scheme not in {'http','https'} or not u.netloc or u.path or u.query or u.fragment or u.username or u.password:raise ValueError('Exact origins required')
    app=FastAPI(docs_url=None,redoc_url=None,openapi_url=None)
    hosts={x.split('://',1)[1] for x in origins}
    @app.exception_handler(RequestValidationError)
    async def invalid_input(request,error):
        return JSONResponse({'detail':'Invalid request fields'},422)
    def principal(request,mutate=False):
        try:return accounts.authenticate(request.cookies.get(COOKIE,''),request.headers.get('x-csrf-token','') if mutate else None)
        except AuthenticationError:raise HTTPException(401 if not mutate else 403,'Authentication or request validation failed')
    @app.middleware('http')
    async def boundary(request,call_next):
        if request.headers.get('host') not in hosts:return JSONResponse({'detail':'Host denied'},403)
        if request.method not in {'GET','HEAD'}:
            if request.headers.get('origin') not in origins or request.headers.get('origin')!=request.url.scheme+'://'+request.headers.get('host') or request.headers.get('content-type','').split(';')[0]!='application/json':return JSONResponse({'detail':'Request denied'},403)
            try:length=int(request.headers.get('content-length','0'))
            except ValueError:return JSONResponse({'detail':'Request denied'},413)
            skill_body=request.url.path=='/console/v2/api/conversation/skills' or request.url.path.startswith('/console/v2/api/conversation/skills/') and request.url.path.endswith('/updates')
            knowledge_body=request.url.path=='/console/v2/api/conversation/knowledge' or request.url.path.startswith('/console/v2/api/conversation/knowledge/') and request.url.path.endswith('/versions')
            maximum=16000 if request.method=='POST' and skill_body else 20000 if request.method=='POST' and knowledge_body else 45000 if request.method=='POST' and (request.url.path in {'/console/v2/api/products','/console/v2/api/conversation/products','/console/v2/api/conversation/drafts'} or request.url.path.startswith('/console/v2/api/conversation/drafts/') or request.url.path=='/console/v2/api/conversation/harness-definitions' or (request.url.path.startswith('/console/v2/api/conversation/harness-definitions/') and request.url.path.endswith('/updates'))) else 20000 if request.method=='POST' and (request.url.path.endswith(('/csv','/turns','/publications'))) else 4096
            if length<0 or length>maximum or len(await request.body())>maximum:return JSONResponse({'detail':'Request too large'},413)
        response=await call_next(request)
        response.headers.update({'Cache-Control':'no-store','X-Content-Type-Options':'nosniff','Referrer-Policy':'no-referrer','X-Frame-Options':'DENY','Content-Security-Policy':"default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"})
        return response
    @app.post('/console/v2/api/login')
    def login(payload:Login,request:Request,response:Response):
        try:token,csrf,who=accounts.login(payload.username,payload.password.get_secret_value(),request.client.host)
        except RateLimited:raise HTTPException(429,'Try again later')
        except AuthenticationError:raise HTTPException(401,'Invalid credentials')
        response.set_cookie(COOKIE,token,httponly=True,samesite='strict',secure=secure_cookie,path='/console/v2',max_age=accounts.TTL)
        response.set_cookie(CSRF_COOKIE,csrf,httponly=False,samesite='strict',secure=secure_cookie,path='/console/v2',max_age=accounts.TTL)
        return {'user':asdict(who),'csrf':csrf}
    @app.get('/console/v2/api/me')
    def me(request:Request):return {'user':asdict(principal(request))}
    @app.post('/console/v2/api/logout')
    def logout(request:Request,response:Response):
        principal(request,True);accounts.logout(request.cookies.get(COOKIE,''))
        response.delete_cookie(COOKIE,path='/console/v2',secure=secure_cookie,httponly=True,samesite='strict');response.delete_cookie(CSRF_COOKIE,path='/console/v2',secure=secure_cookie,samesite='strict')
        return {'ok':True}
    def authenticated(request:Request):
        return principal(request,request.method not in {'GET','HEAD'})
    from .v2_routes import make_router
    app.include_router(make_router(client,authenticated))
    from .conversation_routes import make_router as conversations_router
    app.include_router(conversations_router(client,authenticated,accounts))
    from .platform_routes import make_router as platform_router
    app.include_router(platform_router(client,authenticated,accounts))
    from .harness_routes import make_router as harness_router
    app.include_router(harness_router(client,authenticated))
    from .long_memory_routes import make_router as long_memory_router
    app.include_router(long_memory_router(client,authenticated,accounts))
    static=Path(__file__).parent/'v2_static'
    @app.get('/console/v2')
    @app.get('/console/v2/')
    def index():return FileResponse(static/'index.html')
    @app.get('/console/v2/static/{name}')
    def asset(name:str):
        if name not in {'app.js','style.css','conversation.js','boot.js','shell.js','platform.js','harness.js','long_memory.js','harness_library.js','deployments.js','runtime_relations.js','skills.js','knowledge.js','business.js','icons.svg'}:raise HTTPException(404)
        return FileResponse(static/name)
    return app
